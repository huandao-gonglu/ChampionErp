"""从本款规格提取明示的本体标注。只读取规格文字，不接收物流或包装字段。"""
from decimal import Decimal
import re
from typing import Any
import unicodedata

from .common import _dimension_number_text, explicit_dimension_triplet

_LABELS = {
    "长": "length_cm", "宽": "width_cm", "高": "height_cm",
    "直径": "diameter_cm", "厚": "thickness_cm", "深": "depth_cm",
}
_LABEL = r"(直径|[长宽高厚深]度?)"
_NUMBER = r"(\d{1,6}(?:\.\d{1,4})?)"
_UNIT = r"(mm|cm|毫米|厘米)"
_SINGLE = re.compile(_LABEL + r"[:=]?" + _NUMBER + _UNIT)
_PAIR = re.compile(_NUMBER + _UNIT + r"?[x×*]" + _NUMBER + _UNIT)
_SPEC_KEYS = {"尺寸", "商品尺寸", "产品尺寸", "本体尺寸", "外观尺寸", "规格", "规格尺寸", "大小", "长宽", "长宽高"}
_UNSAFE = re.compile(
    r"包装|外箱|内箱|箱规|整箱|装箱|盒规|包裹|物流|发货|纸箱|礼盒|包装盒|适用|适配|内径|孔径|"
    r"配件|赠品|刀片|线长|折叠|展开|收纳后|伸缩|可调|范围|左右|约|±|package|carton|shipping|"
    r"\d(?:mm|cm|毫米|厘米)?[-~至—–]\d+(?:\.\d+)?(?:mm|cm|毫米|厘米)"
)


def _compact(value: Any) -> str:
    return "".join(unicodedata.normalize("NFKC", str(value or "")).lower().split())


def needs_body_confirmation(match: dict[str, Any]) -> bool:
    """泛称“规格”的旧来源可能实际写的是外箱、部件或未注明单位的三边。"""
    label = _compact(match.get("source_key")) + _compact(match.get("raw_value"))
    return bool(match.get("unit_inferred") or match.get("requires_confirmation") or _UNSAFE.search(label))


def _cm(number: str, unit: str) -> str:
    return _dimension_number_text(Decimal(number) / (10 if unit in {"mm", "毫米"} else 1))


def _read_label(text: str) -> dict[str, str]:
    if match := _PAIR.fullmatch(text):
        if match[2] and match[2] != match[4]:
            return {}
        return {"length_cm": _cm(match[1], match[4]), "width_cm": _cm(match[3], match[4])}
    if triple := explicit_dimension_triplet(text):
        return triple
    if not _SINGLE.sub("", text).strip(",、;"):
        values = {}
        for label, number, unit in _SINGLE.findall(text):
            field = _LABELS[label.removesuffix("度")]
            value = _cm(number, unit)
            if field in values and values[field] != value:
                return {}
            values[field] = value
        return values
    return {}


def specification_dimensions(sku: dict[str, Any]) -> tuple[dict[str, str], str]:
    """不猜单位、不从多个不同尺寸中任选一组、不从组合名称推断整套尺寸。"""
    if sku.get("bundle_components"):
        return {}, ""
    options = sku.get("options") if isinstance(sku.get("options"), dict) else {}
    candidates = []
    for key, value in options.items():
        label = _compact(key).removeprefix("产品").removeprefix("商品")
        if re.fullmatch(_LABEL, label):
            candidates.append(label + _compact(value))
        elif label in _SPEC_KEYS:
            candidates.append(_compact(value))
    raw_name = str(sku.get("name") or "")
    name = _compact(raw_name)
    if name and not _UNSAFE.search(name) and not any(_UNSAFE.search(_compact(k)) for k in options):
        candidates.extend(name.split("/"))
        # 颜色或型号与整段长宽标注用空格隔开。禁止把含空格的三边拆成局部两边。
        if not re.search(r"\s[x×*]|[x×*]\s", raw_name, re.I):
            candidates.extend(_compact(part) for part in raw_name.split() if _PAIR.fullmatch(_compact(part)))
    dimensions = {}
    basis = []
    for candidate in candidates:
        if _UNSAFE.search(candidate):
            continue
        # 款名可含材质、件数等修饰，只读取完整规格或独立括号内的标注。
        parts = re.findall(r"【([^】]+)】|\[([^\]]+)\]|\(([^)]+)\)", candidate)
        for part in [candidate, *("".join(group) for group in parts)]:
            values = _read_label(part)
            if not values or any(Decimal(v) <= 0 for v in values.values()):
                continue
            if any(k in dimensions and Decimal(dimensions[k]) != Decimal(v) for k, v in values.items()):
                return {}, ""
            if any(k not in dimensions for k in values):
                basis.append(part)
            dimensions.update(values)
    return dimensions, "本款规格标注 " + "、".join(basis) if basis else ""
