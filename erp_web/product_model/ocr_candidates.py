"""从标注提取本体候选。缺单位、歧义、混合包装数据或低置信度时只展示文字。"""
from decimal import Decimal
import re
import unicodedata

from erp_web.schemas.sku_ocr import OcrLine

_NUMBER = r"(\d{1,6}(?:\.\d{1,4})?)"
_TRIPLE = re.compile(r"(?<![\d.×*x])" + r"[×*x]".join([_NUMBER] * 3) + r"(cm|厘米|mm|毫米)(?![a-z])")
_LABELED = re.compile(r"(直径|长|宽|高|厚|深)度?[:约]*" + _NUMBER + r"(cm|厘米|mm|毫米)(?![a-z])")
_CAPACITY_SUFFIX = re.compile(r"[,、;]?容量[:约]*" + _NUMBER + r"(?:ml|毫升|l|升)$")
_WEIGHT = re.compile(r"(?:净重|重量|单重|约重|重约)[:约]*" + _NUMBER + r"(千克|公斤|kg|克|g)(?![a-z])")
_AMBIGUOUS = re.compile(
    r"包装|包裝|外箱|内箱|整箱|装箱|含盒|含箱|毛重|发货|运重|套装|整套|砝码|参照物|对照物|总重|合计|共重|包材|带盒|箱规|盒规|gross|package|carton|shipping"
)
_NOT_BODY_WEIGHT = re.compile(r"承重|负重|载重|配重")
_RANGE = re.compile(r"\d(?:kg|g|千克|公斤|克|cm|厘米|mm|毫米)?(?:-|~|至|—|–|±)\d")
_AXES = ("length_cm", "width_cm", "height_cm")
_FIELDS = {"长": "length_cm", "宽": "width_cm", "高": "height_cm",
           "直径": "diameter_cm", "厚": "thickness_cm", "深": "depth_cm"}
_PARTIAL_UNCLEAR = re.compile(r"行程|调节|伸缩|伸展|升降|举升|最低|最高|配件|局部|工具箱|手提箱|收纳箱|收纳盒")


def ocr_candidates(lines: list[OcrLine]) -> dict[str, float]:
    texts = [unicodedata.normalize("NFKC", line["text"]).lower().replace("約", "约") for line in lines]
    texts = ["".join(text.split()) for text in texts]
    if _AMBIGUOUS.search("".join(texts)):
        return {}
    dimensions, weights = set(), set()
    labels: dict[str, set[Decimal]] = {}
    low_dimension = low_weight = False
    for line, text in zip(lines, texts):
        low = line["score"] < 0.90 or bool(_RANGE.search(text))
        for a, b, c, unit in _TRIPLE.findall(text):
            low_dimension |= low
            scale = 10 if unit in ("mm", "毫米") else 1
            dimensions.add(tuple(Decimal(n) / scale for n in (a, b, c)))
        for label, n, unit in _LABELED.findall(text):
            low_dimension |= low
            labels.setdefault(label, set()).add(Decimal(n) / (10 if unit in ("mm", "毫米") else 1))
        if _NOT_BODY_WEIGHT.search(text):
            continue
        for n, unit in _WEIGHT.findall(text):
            low_weight |= low
            weights.add(Decimal(n) / (1000 if unit in ("克", "g") else 1))
    result = {}
    if not low_weight and len(weights) == 1 and (weight := next(iter(weights))) > 0:
        result["weight_kg"] = float(weight)
    if low_dimension or any(len(values) != 1 for values in labels.values()):
        return result
    sizes = {k: next(iter(v)) for k, v in labels.items()}
    if all(k in sizes for k in "长宽高"):
        dimensions.add(tuple(sizes[k] for k in "长宽高"))
    # 一行可连续标注多条边，末尾容量只作分隔。剩余文字可能指向部件，交给精读。
    clean_labels = set()
    if not _PARTIAL_UNCLEAR.search("".join(texts)):
        for text in texts:
            edges = _CAPACITY_SUFFIX.sub("", text)
            if not _LABELED.sub("", edges).strip(",、;"):
                clean_labels.update(label for label, _, _ in _LABELED.findall(edges))
    for label in clean_labels:
        if label in {"厚", "深"} or (not dimensions and "直径" not in sizes):
            if sizes[label] > 0:
                result[_FIELDS[label]] = float(sizes[label])
    if "直径" in clean_labels and "高" in clean_labels:
        dimensions.add((sizes["直径"], sizes["直径"], sizes["高"]))
    if len(dimensions) == 1:
        triple = next(iter(dimensions))
        if any(k in sizes and sizes[k] != v for k, v in zip("长宽高", triple)):
            return result
        if "直径" in sizes and triple[:2] != (sizes["直径"],) * 2:
            return result
        if min(triple) > 0:
            result.update({k: float(v) for k, v in zip(_AXES, triple)})
            if "直径" in clean_labels:
                result["diameter_cm"] = float(sizes["直径"])
    elif not dimensions and "直径" in clean_labels and sizes["直径"] > 0:
        result["diameter_cm"] = float(sizes["直径"])
    return result
