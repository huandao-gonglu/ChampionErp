"""Yandex 在线商品到 Ozon 模板的纯确定性属性映射与格式清洗逻辑。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from erp_web.schemas.online_products import OnlineListing
from erp_web.services.ozon_category_template import OzonCategoryTemplate, TemplateAttribute

# Yandex 长度/重量单位 ID（已核对真实快照）
YANDEX_UNIT_CM = 8
YANDEX_UNIT_MM = 6145200
YANDEX_UNIT_G = 6146429
YANDEX_UNIT_KG = 6146430

# Yandex 常见全局参数 ID
YANDEX_PARAM_COLOR_NAME = "14871214"       # Название цвета от производителя
YANDEX_PARAM_COLOR_FILTER = "13887626"     # Цвет для фильтра
YANDEX_PARAM_PACK_CONTENTS = "16382542"    # Подробная комплектация
YANDEX_PARAM_UNITS_PER_PACK = "14805583"   # Единиц в одной упаковке
YANDEX_PARAM_PACKS_IN_ITEM = "33663230"    # Количество упаковок в товаре
YANDEX_PARAM_COUNTRY = "16064056"          # Страна производства
YANDEX_PARAM_MATERIAL = "17352854"         # Материал
YANDEX_PARAM_WEIGHT = "23674510"           # Вес（净重）
YANDEX_PARAM_LENGTH = "23674610"           # Длина
YANDEX_PARAM_WIDTH = "23679910"            # Ширина
YANDEX_PARAM_HEIGHT = "14805336"           # Высота
YANDEX_PARAM_GENDER = "14805991"           # Пол
YANDEX_PARAM_AUDIENCE = "44250970"         # Целевая аудитория

# Ozon 通用属性 ID
OZON_ATTR_DESCRIPTION = "4191"       # 简介
OZON_ATTR_DIMENSIONS_MM = "4382"     # 尺寸，毫米（长x宽x高）
OZON_ATTR_NET_WEIGHT_G = "4383"      # 商品重量，克
OZON_ATTR_PACK_CONTENTS = "4384"     # 配套
OZON_ATTR_COUNTRY = "4389"           # 原产国
OZON_ATTR_MATERIAL = "6383"          # 材料
OZON_ATTR_ITEM_COUNT = "6949"        # 物品数量
OZON_ATTR_LENGTH_CM = "8415"         # 长度，厘米
OZON_ATTR_COLOR = "10096"            # 商品颜色
OZON_ATTR_COLOR_NAME = "10097"       # 颜色名称
OZON_ATTR_FACTORY_PACK = "11650"     # 原厂包装数量
OZON_ATTR_HASHTAGS = "23171"         # #主题标签
OZON_ATTR_GENDER = "9163"            # 性别
OZON_ATTR_TARGET_AUDIENCE = "9390"   # 目标受众

# 俄文筛选色 -> Ozon 中文颜色候选（按优先顺序尝试匹配模板 LookupData）
RU_TO_ZH_COLORS: dict[str, tuple[str, ...]] = {
    "белый": ("白色",),
    "черный": ("黑色",),
    "чёрный": ("黑色",),
    "матовый черный": ("哑光黑色", "黑色"),
    "серый": ("灰色",),
    "светло-серый": ("浅灰色", "灰色"),
    "темно-серый": ("深灰色", "灰色"),
    "красный": ("红色",),
    "синий": ("蓝色",),
    "темно-синий": ("深蓝色", "蓝色"),
    "голубой": ("天蓝色", "浅蓝色", "蓝色"),
    "светло-голубой": ("浅蓝色", "天蓝色"),
    "лазурный": ("蔚蓝色", "天蓝色"),
    "зеленый": ("绿色",),
    "зелёный": ("绿色",),
    "светло-зеленый": ("浅绿色", "淡绿色", "绿色"),
    "светло-зелёный": ("浅绿色", "淡绿色", "绿色"),
    "темно-зеленый": ("深绿色", "绿色"),
    "темно-зелёный": ("深绿色", "绿色"),
    "салатовый": ("淡绿色", "浅绿色", "绿色"),
    "желтый": ("黄色",),
    "жёлтый": ("黄色",),
    "светло-желтый": ("浅黄色", "黄色"),
    "горчичный": ("芥末黄", "黄色"),
    "оранжевый": ("橙色",),
    "розовый": ("粉红色",),
    "светло-розовый": ("浅粉色", "粉红色"),
    "темно-розовый": ("深粉红色", "粉红色"),
    "фиолетовый": ("紫色",),
    "сиреневый": ("淡紫色", "浅紫色", "紫色"),
    "светло-фиолетовый": ("浅紫色", "淡紫色", "紫色"),
    "коричневый": ("棕色",),
    "светло-коричневый": ("浅棕色", "棕色"),
    "темно-коричневый": ("深棕色", "棕色"),
    "шоколадный": ("巧克力色", "深棕色", "棕色"),
    "бежевый": ("米色",),
    "светло-бежевый": ("浅米色", "米色"),
    "темно-бежевый": ("深米色", "米色"),
    "кремовый": ("奶油色", "米色"),
    "слоновая кость": ("象牙白", "白色"),
    "золотой": ("金色",),
    "золотистый": ("金色",),
    "серебряный": ("银色",),
    "серебристый": ("银色",),
    "хром": ("铬色", "银色"),
    "медный": ("铜色",),
    "бронзовый": ("青铜色", "铜色"),
    "бордовый": ("酒红色", "深酒红色", "红色"),
    "малиновый": ("红莓色", "紫红色", "红色"),
    "фуксия": ("紫红色", "红紫色"),
    "коралловый": ("珊瑚色", "橙色"),
    "оливковый": ("橄榄色", "绿色"),
    "хаки": ("卡其色",),
    "бирюзовый": ("青色", "天蓝色"),
    "прозрачный": ("透明",),
    "разноцветный": ("多色",),
    "мультиколор": ("多色",),
    "перламутровый": ("珠光色",),
    "зеркальный": ("镜的", "银色"),
}

# 俄文国家名 -> Ozon 中文原产国候选
RU_TO_ZH_COUNTRIES: dict[str, tuple[str, ...]] = {
    "китай": ("中国",),
    "china": ("中国",),
    "россия": ("俄罗斯",),
    "российская федерация": ("俄罗斯",),
    "беларусь": ("白俄罗斯",),
    "белоруссия": ("白俄罗斯",),
    "турция": ("土耳其",),
    "вьетнам": ("越南",),
    "корея": ("韩国",),
    "южная корея": ("韩国",),
    "республика корея": ("韩国",),
    "япония": ("日本",),
    "германия": ("德国",),
    "италия": ("意大利",),
    "франция": ("法国",),
    "испания": ("西班牙",),
    "польша": ("波兰",),
    "сша": ("美国",),
    "индия": ("印度",),
    "таиланд": ("泰国",),
    "индонезия": ("印度尼西亚",),
    "малайзия": ("马来西亚",),
    "тайвань": ("中国（台湾）", "台湾"),
    "гонконг": ("中国（香港）", "香港"),
    "казахстан": ("哈萨克斯坦",),
    "узбекистан": ("乌兹别克斯坦",),
    "великобритания": ("英国",),
}

# 俄文常见材质 -> Ozon 中文材料候选（按优先顺序匹配模板 LookupData）
RU_TO_ZH_MATERIALS: dict[str, tuple[str, ...]] = {
    "нержавеющая сталь": ("不锈钢",),
    "сталь": ("不锈钢", "钢"),
    "углеродистая сталь": ("碳钢", "钢"),
    "пластик": ("塑料", "ABS塑料", "PP塑料"),
    "abs": ("ABS塑料", "ABS"),
    "abs пластик": ("ABS塑料",),
    "abs-пластик": ("ABS塑料",),
    "абс-пластик": ("ABS塑料",),
    "абс пластик": ("ABS塑料",),
    "полипропилен": ("聚丙烯", "PP塑料", "塑料"),
    "pp": ("PP塑料", "聚丙烯"),
    "полиэтилен": ("聚乙烯",),
    "пвх": ("PVC", "聚氯乙烯"),
    "pvc": ("PVC", "聚氯乙烯"),
    "силикон": ("硅胶", "硅树脂"),
    "акрил": ("亚克力", "丙烯酸", "有机玻璃"),
    "металл": ("金属",),
    "алюминий": ("铝", "铝合金"),
    "алюминиевый сплав": ("铝合金", "铝"),
    "дерево": ("木材", "木", "实木"),
    "древесина": ("木材", "木"),
    "бамбук": ("竹", "竹子"),
    "стекло": ("玻璃",),
    "керамика": ("陶瓷",),
    "фарфор": ("瓷", "陶瓷"),
    "текстиль": ("纺织品", "织物", "布料"),
    "ткань": ("织物", "纺织品", "布料"),
    "хлопок": ("棉",),
    "полиэстер": ("聚酯纤维", "涤纶"),
    "плюш": ("毛绒",),
    "микрофибра": ("超细纤维",),
    "нейлон": ("尼龙",),
    "резина": ("橡胶",),
    "кожа": ("天然皮革", "皮革"),
    "натуральная кожа": ("天然皮革", "皮革"),
    "искусственная кожа": ("人造革", "人造皮革"),
    "экокожа": ("生态皮革", "人造革"),
    "картон": ("纸板",),
    "бумага": ("纸",),
    "поролон": ("泡沫", "海绵"),
    "губка": ("海绵",),
    "медь": ("铜",),
    "латунь": ("黄铜",),
    "титан": ("钛",),
    "цинковый сплав": ("锌合金",),
    "смола": ("树脂",),
    "люфа": ("丝瓜络",),
    "камень": ("石头", "石材"),
    "мрамор": ("大理石",),
    "eva": ("EVA", "EVA材料"),
    "эва": ("EVA", "EVA材料"),
    "tpr": ("TPR", "热塑性橡胶"),
}

RU_TO_ZH_GENDER: dict[str, tuple[str, ...]] = {
    "мужской": ("男性", "男", "男士"),
    "женский": ("女性", "女", "女士"),
    "унисекс": ("男女通用", "中性", "通用"),
}

RU_TO_ZH_AUDIENCE: dict[str, tuple[str, ...]] = {
    "детская": ("儿童", "小孩"),
    "взрослая": ("成人", "成年人"),
}

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_HASHTAG_TOKEN = re.compile(r"#[A-Za-z0-9_\u0400-\u04ff\u4e00-\u9fff]{1,29}")
_DIM_SEP = re.compile(r"\s*[×xхXХ*]\s*")


def _clean_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _CONTROL_CHARS.sub("", value).strip()


def _format_decimal(amount: Decimal) -> str:
    if not amount.is_finite() or amount <= 0 or amount > 10**12:
        return ""
    text = format(amount, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _parse_positive_decimal(value: object) -> Decimal | None:
    try:
        text = str(value).strip().replace(",", ".")
        amount = Decimal(text)
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite() or amount <= 0 or amount > 10**12:
        return None
    return amount


def _to_cm(row: dict) -> Decimal | None:
    amount = _parse_positive_decimal(row.get("value"))
    if amount is None:
        return None
    unit = row.get("unitId")
    if unit == YANDEX_UNIT_CM:
        return amount
    if unit == YANDEX_UNIT_MM:
        return amount / Decimal(10)
    return None


def _to_mm(row: dict) -> Decimal | None:
    amount = _parse_positive_decimal(row.get("value"))
    if amount is None:
        return None
    unit = row.get("unitId")
    if unit == YANDEX_UNIT_MM:
        return amount
    if unit == YANDEX_UNIT_CM:
        return amount * Decimal(10)
    return None


def _to_grams(row: dict) -> Decimal | None:
    amount = _parse_positive_decimal(row.get("value"))
    if amount is None:
        return None
    unit = row.get("unitId")
    if unit == YANDEX_UNIT_G:
        return amount
    if unit == YANDEX_UNIT_KG:
        return amount * Decimal(1000)
    return None


def _match_dictionary_values(
    raw_values: list[str],
    ru_map: dict[str, tuple[str, ...]],
    attr: TemplateAttribute,
) -> str:
    if not attr.options:
        return ""
    matched: list[str] = []
    for raw in raw_values:
        text = _clean_text(raw)
        if not text:
            continue
        # 支持源值中逗号/斜杠/分号拼接的多个词
        tokens = [part.strip() for part in re.split(r"[,;/，；]+", text) if part.strip()]
        for token in tokens:
            key = token.casefold()
            # 1) 先看是否直接命中模板选项
            direct = attr.option_lookup.get(key)
            if direct is not None:
                if direct not in matched:
                    matched.append(direct)
                continue
            # 2) 再按俄->中对照表匹配模板选项
            for candidate in ru_map.get(key, ()):
                canonical = attr.option_lookup.get(candidate.casefold())
                if canonical is not None:
                    if canonical not in matched:
                        matched.append(canonical)
                    break
    if not matched:
        return ""
    if attr.is_collection:
        if attr.max_value_count > 0:
            matched = matched[:attr.max_value_count]
        return ";".join(matched)
    return matched[0]


def _group_yandex_params(listing: OnlineListing) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in listing.content.get("attributes", []):
        if not isinstance(row, dict):
            continue
        pid = str(row.get("parameterId", row.get("id", ""))).strip()
        if pid:
            grouped.setdefault(pid, []).append(row)
    return grouped


def map_yandex_attributes_to_template(
    listing: OnlineListing,
    template: OzonCategoryTemplate,
) -> dict[str, str]:
    """根据已同步的 Yandex 快照与 Ozon 模板元数据，生成确定性属性值映射（key 为列字母）。"""
    offer = listing.snapshot.get("offer", {}) if isinstance(listing.snapshot, dict) else {}
    params = _group_yandex_params(listing)
    mapped: dict[str, str] = {}

    def _set_by_id(attr_id: str, value: str) -> None:
        attr = template.attributes_by_id.get(attr_id)
        if attr is None or not value:
            return
        normalized, err = template.validate_attribute_value(attr.column, value, strict_dictionary=bool(attr.options))
        if not err and normalized:
            mapped[attr.column] = normalized

    # 1. 简介（4191）<- Yandex offer.description / content.description
    description = _clean_text(offer.get("description") or listing.content.get("description") or "")
    if description:
        _set_by_id(OZON_ATTR_DESCRIPTION, description[:32767])

    # 2. 颜色名称（10097）<- Yandex 14871214（制造商颜色名）
    color_names = [_clean_text(row.get("value")) for row in params.get(YANDEX_PARAM_COLOR_NAME, [])]
    color_names = [v for v in color_names if v]
    if color_names:
        _set_by_id(OZON_ATTR_COLOR_NAME, color_names[0])

    # 3. 商品颜色（10096）<- Yandex 13887626（筛选色，按俄->中色表严格匹配模板字典）
    if (color_attr := template.attributes_by_id.get(OZON_ATTR_COLOR)) is not None:
        raw_colors = [str(row.get("value") or "") for row in params.get(YANDEX_PARAM_COLOR_FILTER, [])]
        matched_color = _match_dictionary_values(raw_colors, RU_TO_ZH_COLORS, color_attr)
        if matched_color:
            mapped[color_attr.column] = matched_color

    # 4. 配套（4384）<- Yandex 16382542（详细配套）
    pack_contents = [_clean_text(row.get("value")) for row in params.get(YANDEX_PARAM_PACK_CONTENTS, [])]
    pack_contents = [v for v in pack_contents if v]
    if pack_contents:
        _set_by_id(OZON_ATTR_PACK_CONTENTS, "; ".join(dict.fromkeys(pack_contents)))

    # 5. 物品数量（6949）<- Yandex 14805583（单包件数）
    for row in params.get(YANDEX_PARAM_UNITS_PER_PACK, []):
        amount = _parse_positive_decimal(row.get("value"))
        if amount is not None and amount == amount.to_integral_value():
            _set_by_id(OZON_ATTR_ITEM_COUNT, _format_decimal(amount))
            break

    # 6. 原厂包装数量（11650）<- Yandex 33663230（商品包含包装数）
    for row in params.get(YANDEX_PARAM_PACKS_IN_ITEM, []):
        amount = _parse_positive_decimal(row.get("value"))
        if amount is not None and amount == amount.to_integral_value():
            _set_by_id(OZON_ATTR_FACTORY_PACK, _format_decimal(amount))
            break

    # 7. 原产国（4389）<- Yandex 16064056 或 offer.manufacturerCountries
    if (country_attr := template.attributes_by_id.get(OZON_ATTR_COUNTRY)) is not None:
        raw_countries = [str(row.get("value") or "") for row in params.get(YANDEX_PARAM_COUNTRY, [])]
        mfg_countries = offer.get("manufacturerCountries")
        if isinstance(mfg_countries, list):
            raw_countries.extend(str(item or "") for item in mfg_countries)
        matched_country = _match_dictionary_values(raw_countries, RU_TO_ZH_COUNTRIES, country_attr)
        if matched_country:
            mapped[country_attr.column] = matched_country

    # 8. 材料（6383）<- Yandex 17352854（高频材质俄->中对照，严格匹配模板字典）
    if (mat_attr := template.attributes_by_id.get(OZON_ATTR_MATERIAL)) is not None:
        raw_materials = [str(row.get("value") or "") for row in params.get(YANDEX_PARAM_MATERIAL, [])]
        matched_material = _match_dictionary_values(raw_materials, RU_TO_ZH_MATERIALS, mat_attr)
        if matched_material:
            mapped[mat_attr.column] = matched_material

    # 9. 商品重量，克（4383，净重）<- 仅取 Yandex 23674510（明确带克/千克单位的净重）
    for row in params.get(YANDEX_PARAM_WEIGHT, []):
        grams = _to_grams(row)
        if grams is not None:
            _set_by_id(OZON_ATTR_NET_WEIGHT_G, _format_decimal(grams))
            break

    # 10. 长度，厘米（8415）与 尺寸，毫米（4382）<- 显式单位的成品长/宽/高
    length_cm = next((val for row in params.get(YANDEX_PARAM_LENGTH, []) if (val := _to_cm(row)) is not None), None)
    width_cm = next((val for row in params.get(YANDEX_PARAM_WIDTH, []) if (val := _to_cm(row)) is not None), None)
    height_cm = next((val for row in params.get(YANDEX_PARAM_HEIGHT, []) if (val := _to_cm(row)) is not None), None)
    if length_cm is not None:
        _set_by_id(OZON_ATTR_LENGTH_CM, _format_decimal(length_cm))
    elif template.category == "圣诞装饰品" and width_cm is not None and height_cm is not None and width_cm == height_cm:
        _set_by_id(OZON_ATTR_LENGTH_CM, _format_decimal(width_cm))

    length_mm = next((val for row in params.get(YANDEX_PARAM_LENGTH, []) if (val := _to_mm(row)) is not None), None)
    width_mm = next((val for row in params.get(YANDEX_PARAM_WIDTH, []) if (val := _to_mm(row)) is not None), None)
    height_mm = next((val for row in params.get(YANDEX_PARAM_HEIGHT, []) if (val := _to_mm(row)) is not None), None)
    if length_mm is not None and width_mm is not None and height_mm is not None:
        dims_text = f"{_format_decimal(length_mm)}x{_format_decimal(width_mm)}x{_format_decimal(height_mm)}"
        _set_by_id(OZON_ATTR_DIMENSIONS_MM, dims_text)

    # 11. 性别 / 目标受众（如模板存在对应属性）
    if (gender_attr := template.attributes_by_id.get(OZON_ATTR_GENDER)) is not None:
        raw_genders = [str(row.get("value") or "") for row in params.get(YANDEX_PARAM_GENDER, [])]
        matched_gender = _match_dictionary_values(raw_genders, RU_TO_ZH_GENDER, gender_attr)
        if matched_gender:
            mapped[gender_attr.column] = matched_gender
    if (audience_attr := template.attributes_by_id.get(OZON_ATTR_TARGET_AUDIENCE)) is not None:
        raw_aud = [str(row.get("value") or "") for row in params.get(YANDEX_PARAM_AUDIENCE, [])]
        matched_aud = _match_dictionary_values(raw_aud, RU_TO_ZH_AUDIENCE, audience_attr)
        if matched_aud:
            mapped[audience_attr.column] = matched_aud

    return mapped


def sanitize_ai_attribute_value(
    template: OzonCategoryTemplate,
    column: str,
    raw_value: object,
) -> tuple[str, str]:
    """对 AI 生成的单个属性值执行模板级硬校验与规范化，返回 (安全值, 丢弃原因)。"""
    text = _clean_text(str(raw_value or ""))
    if not text:
        return "", ""
    if len(text) > 32767:
        return "", "内容过长"
    if column == "type":
        if not template.type_options:
            return text, ""
        lookup = {opt.strip().casefold(): opt for opt in template.type_options}
        matched = lookup.get(text.casefold())
        return (matched, "") if matched else ("", f"类型不在模板选项中：{text[:30]}")

    attr = template.attributes.get(column)
    if attr is None or not attr.ai_fillable:
        return "", "非可自动补全属性"

    # 特殊格式属性硬校验：#主题标签
    if attr.attr_id == OZON_ATTR_HASHTAGS:
        tags = list(dict.fromkeys(_HASHTAG_TOKEN.findall(text)))[:30]
        if not tags:
            return "", "主题标签格式不合法"
        return " ".join(tags), ""

    # 特殊格式属性硬校验：尺寸，毫米（长x宽x高）
    if attr.attr_id == OZON_ATTR_DIMENSIONS_MM:
        parts = [_parse_positive_decimal(p) for p in _DIM_SEP.split(text)]
        if len(parts) == 3 and all(p is not None for p in parts):
            return "x".join(_format_decimal(p) for p in parts if p is not None), ""
        return "", f"尺寸格式不符合长x宽x高：{text[:30]}"

    # 数值型属性
    if attr.value_type in {"Integer", "Decimal"} and not attr.is_collection:
        num = _parse_positive_decimal(text)
        if num is None or (attr.value_type == "Integer" and num != num.to_integral_value()):
            return "", f"数值格式不合法：{text[:30]}"
        return _format_decimal(num), ""

    # 布尔型属性
    if attr.value_type == "Boolean":
        normalized, err = template.validate_attribute_value(column, text, strict_dictionary=True)
        return ("", err) if err else (normalized, "")

    # 字典型属性：AI 输出一律严格匹配模板 LookupData，过滤任何不在字典中的幻觉值
    if attr.options:
        parts = [part.strip() for part in re.split(r"[;；\n]+", text) if part.strip()] if attr.is_collection else [text]
        matched: list[str] = []
        for part in parts:
            canonical = attr.option_lookup.get(part.casefold())
            if canonical is not None and canonical not in matched:
                matched.append(canonical)
        if not matched:
            return "", f"选项不在模板字典中：{text[:40]}"
        if attr.is_collection:
            if attr.max_value_count > 0:
                matched = matched[:attr.max_value_count]
            return ";".join(matched), ""
        return matched[0], ""

    return text, ""


__all__ = [
    "OZON_ATTR_COLOR",
    "OZON_ATTR_COLOR_NAME",
    "OZON_ATTR_COUNTRY",
    "OZON_ATTR_DESCRIPTION",
    "OZON_ATTR_DIMENSIONS_MM",
    "OZON_ATTR_FACTORY_PACK",
    "OZON_ATTR_HASHTAGS",
    "OZON_ATTR_ITEM_COUNT",
    "OZON_ATTR_LENGTH_CM",
    "OZON_ATTR_MATERIAL",
    "OZON_ATTR_NET_WEIGHT_G",
    "OZON_ATTR_PACK_CONTENTS",
    "map_yandex_attributes_to_template",
    "sanitize_ai_attribute_value",
]
