from __future__ import annotations

import re
from typing import Any

from .common import parse_dimension_measurement

_IGNORED_DIMENSION_KEYS = ("容量", "电源线", "线长", "功率", "重量", "厚度")
_CARTON_DIMENSION_TOKENS = ("外箱", "箱规", "装箱", "整箱", "每箱")
_PACKAGE_DIMENSION_TOKENS = ("包装", "包裹", "物流")
_GENERIC_CATEGORY_VALUES = {"", "其他", "其它", "通用", "未知", "无"}

_IGNORED_WEIGHT_KEYS = ("外箱", "整箱", "箱重", "每箱", "承重", "载重", "限重", "克重")
_PACKAGE_WEIGHT_TOKENS = ("毛重", "包装重", "包裹重", "物流重", "带包装")
_PRODUCT_WEIGHT_TOKENS = ("净重", "产品重", "商品重", "单品重", "自重", "重量")
_WEIGHT_VALUE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|千克|公斤|g|克)", flags=re.I)


def _compact_attribute_key(value: Any) -> str:
    """移除属性名中的空格和装饰符，保留中文及字母数字用于语义匹配。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value or "").lower())


def _dimension_scope(key: str) -> str:
    if any(token in key for token in _CARTON_DIMENSION_TOKENS):
        return "carton"
    if any(token in key for token in _PACKAGE_DIMENSION_TOKENS):
        return "package"
    return "product"


def _dimension_key_score(key: str) -> int:
    if not key or any(token in key for token in _IGNORED_DIMENSION_KEYS):
        return 0
    scope = _dimension_scope(key)
    if "体积" in key:
        return 90 if scope in {"package", "carton"} else 0
    if "长宽高" in key:
        return 100
    if "尺寸" in key:
        score = 70
        if scope in {"package", "carton"}:
            score += 25
        elif any(token in key for token in ("外观", "机身", "本体", "产品", "商品")):
            score += 18
        return score
    if "箱规" in key:
        return 80
    if "规格" in key:
        return 40
    return 0


def _dimension_candidates(attributes: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for source_key, raw_value in attributes.items():
        key = _compact_attribute_key(source_key)
        value = str(raw_value or "").strip()
        score = _dimension_key_score(key)
        normalized, unit, unit_inferred = parse_dimension_measurement(
            value,
            unit_hint=key,
            default_unit="mm",
        )
        if not score or not all(normalized.values()):
            continue
        candidates.append(
            {
                "source_key": str(source_key).strip(),
                "raw_value": value,
                "score": score,
                "scope": _dimension_scope(key),
                "unit": unit,
                "unit_inferred": unit_inferred,
                "requires_confirmation": False,
                "normalized": normalized,
            }
        )
    return candidates


def _best_dimension_candidate(
    candidates: list[dict[str, Any]],
    scope: str,
) -> dict[str, Any]:
    return max(
        (item for item in candidates if item.get("scope") == scope),
        key=lambda item: (int(item["score"]), -len(item["source_key"])),
        default={},
    )


def _category_key_score(key: str) -> int:
    if not key or any(token in key for token in ("类目属性", "分类编码", "分类号")):
        return 0
    if "类目" in key:
        return 100
    if "品类" in key:
        return 95
    if "分类" in key:
        return 85
    if "产品类型" in key or "商品类型" in key:
        return 75
    return 0


def _match_category(attributes: dict[str, Any]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    for source_key, raw_value in attributes.items():
        key = _compact_attribute_key(source_key)
        value = str(raw_value or "").strip()
        score = _category_key_score(key)
        if not score or not value or value in _GENERIC_CATEGORY_VALUES or len(value) > 120:
            continue
        candidates.append({"source_key": str(source_key).strip(), "value": value, "score": score})
    return max(candidates, key=lambda item: (int(item["score"]), -len(item["source_key"])), default={})


def _weight_scope_and_score(key: str) -> tuple[str, int]:
    if not key or any(token in key for token in _IGNORED_WEIGHT_KEYS):
        return "", 0
    if any(token in key for token in _PACKAGE_WEIGHT_TOKENS):
        return "package", 95 if "毛重" in key else 85
    if any(token in key for token in _PRODUCT_WEIGHT_TOKENS):
        if "净重" in key:
            return "product", 95
        if any(token in key for token in ("产品重", "商品重", "单品重", "自重")):
            return "product", 85
        return "product", 60
    return "", 0


def _parse_weight_kg_from_attribute(raw_value: str, key: str) -> tuple[str, str]:
    text_val = str(raw_value or "").strip()
    if not text_val:
        return "", ""
    match = _WEIGHT_VALUE_RE.search(text_val)
    unit = ""
    raw_num = ""
    if match:
        raw_num = match.group(1).replace(",", ".")
        unit = match.group(2).lower()
    else:
        num_match = re.fullmatch(r"\d+(?:[.,]\d+)?", text_val)
        if not num_match:
            return "", ""
        raw_num = text_val.replace(",", ".")
        if any(tok in key for tok in ("kg", "千克", "公斤")):
            unit = "kg"
        elif any(tok in key for tok in ("克", "g")):
            unit = "g"
        else:
            return "", ""
    try:
        number = float(raw_num)
    except ValueError:
        return "", ""
    if number <= 0:
        return "", ""
    if unit in {"g", "克"}:
        return f"{number / 1000:g}", "g"
    return f"{number:g}", "kg"


def _weight_candidates(attributes: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for source_key, raw_value in attributes.items():
        key = _compact_attribute_key(source_key)
        scope, score = _weight_scope_and_score(key)
        if not scope or not score:
            continue
        value = str(raw_value or "").strip()
        kg_text, unit = _parse_weight_kg_from_attribute(value, key)
        if not kg_text:
            continue
        candidates.append(
            {
                "source_key": str(source_key).strip(),
                "raw_value": value,
                "score": score,
                "scope": scope,
                "unit": unit,
                "weight_kg": kg_text,
            }
        )
    return candidates


def infer_source_attribute_matches(attributes: dict[str, Any] | None) -> dict[str, Any]:
    """从供应商属性中按字段语义提取候选值，不依赖属性名的完全一致。"""
    clean_attributes = attributes if isinstance(attributes, dict) else {}
    matches: dict[str, Any] = {}
    category = _match_category(clean_attributes)
    dimension_candidates = _dimension_candidates(clean_attributes)
    product_dimensions = _best_dimension_candidate(dimension_candidates, "product")
    package_dimensions = _best_dimension_candidate(dimension_candidates, "package")
    carton_dimensions = _best_dimension_candidate(dimension_candidates, "carton")
    weight_candidates = _weight_candidates(clean_attributes)
    product_weight = _best_dimension_candidate(weight_candidates, "product")
    package_weight = _best_dimension_candidate(weight_candidates, "package")
    if category:
        matches["category"] = category
    if product_dimensions or package_dimensions:
        matches["dimensions"] = product_dimensions or package_dimensions
    if product_dimensions:
        matches["product_dimensions"] = product_dimensions
    if package_dimensions:
        matches["package_dimensions"] = package_dimensions
    if carton_dimensions:
        matches["carton_dimensions"] = carton_dimensions
    if product_weight:
        matches["product_weight"] = product_weight
    if package_weight:
        matches["package_weight"] = package_weight
    return matches


def source_product_dimensions(source: dict[str, Any] | None) -> dict[str, str]:
    """返回产品本体尺寸（不含整箱箱规或显式包装尺寸）。"""
    source = source if isinstance(source, dict) else {}
    matches = source.get("attribute_matches") if isinstance(source.get("attribute_matches"), dict) else {}
    product_match = matches.get("product_dimensions") if isinstance(matches.get("product_dimensions"), dict) else {}
    if not product_match:
        dim_match = matches.get("dimensions") if isinstance(matches.get("dimensions"), dict) else {}
        if dim_match.get("scope") == "product":
            product_match = dim_match
    normalized = product_match.get("normalized") if isinstance(product_match.get("normalized"), dict) else {}
    if normalized:
        return {
            "length_cm": str(normalized.get("length_cm") or "").strip(),
            "width_cm": str(normalized.get("width_cm") or "").strip(),
            "height_cm": str(normalized.get("height_cm") or "").strip(),
        }
    dimensions = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else {}
    return {
        "length_cm": str(dimensions.get("length_cm") or dimensions.get("lengthCm") or "").strip(),
        "width_cm": str(dimensions.get("width_cm") or dimensions.get("widthCm") or "").strip(),
        "height_cm": str(dimensions.get("height_cm") or dimensions.get("heightCm") or "").strip(),
    }


def source_package_dimensions(source: dict[str, Any] | None) -> dict[str, str]:
    """返回来源明确标注为包装/包裹/物流的尺寸，绝不把产品本体尺寸或整箱箱规当成单件包裹尺寸。"""

    source = source if isinstance(source, dict) else {}
    matches = source.get("attribute_matches") if isinstance(source.get("attribute_matches"), dict) else {}
    package_match = matches.get("package_dimensions") if isinstance(matches.get("package_dimensions"), dict) else {}
    dimensions_match = matches.get("dimensions") if isinstance(matches.get("dimensions"), dict) else {}
    matched = package_match or (dimensions_match if dimensions_match.get("scope") == "package" else {})
    normalized = matched.get("normalized") if isinstance(matched.get("normalized"), dict) else {}
    if normalized:
        return {
            "length_cm": str(normalized.get("length_cm") or "").strip(),
            "width_cm": str(normalized.get("width_cm") or "").strip(),
            "height_cm": str(normalized.get("height_cm") or "").strip(),
        }
    pkg = source.get("package_dimensions") if isinstance(source.get("package_dimensions"), dict) else {}
    if pkg:
        return {
            "length_cm": str(pkg.get("length_cm") or pkg.get("lengthCm") or "").strip(),
            "width_cm": str(pkg.get("width_cm") or pkg.get("widthCm") or "").strip(),
            "height_cm": str(pkg.get("height_cm") or pkg.get("heightCm") or "").strip(),
        }
    return {"length_cm": "", "width_cm": "", "height_cm": ""}


__all__ = ["infer_source_attribute_matches", "source_package_dimensions", "source_product_dimensions"]
