"""套图视觉风格预设、平台图片规范与三层提示词合成服务。"""

from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
from typing import Any

from erp_web.schemas.image_presets import (
    ALLOWED_PRESET_PLATFORMS,
    ImagePresetSlot,
    ImagePresetsConfiguration,
    ImageStylePreset,
)
from . import ai_prompt_templates

_PLATFORM_PRESETS_PATH = Path(__file__).resolve().parents[1] / "assets" / "account-defaults" / "presets" / "platforms.json"

DEFAULT_PRESET_BY_PLATFORM: dict[str, str] = {
    "mercadolibre": "clean_white_ecom",
    "yandex": "yandex_vertical_info",
    "ozon": "yandex_vertical_info",
}


def _slot(key: str, title: str, role: str, prompt: str) -> ImagePresetSlot:
    return ImagePresetSlot(key=key, title=title, role=role, prompt=prompt)


BUILTIN_IMAGE_PRESETS: tuple[ImageStylePreset, ...] = (
    ImageStylePreset(
        id="clean_white_ecom",
        name="极简白底高转化",
        description="纯白/极浅中性影棚质感，主图零文字杂物，副图清爽留白与少量精准卖点标注，适配美客多及全平台通用。",
        builtin=True,
        platforms=["mercadolibre", "yandex", "ozon"],
        aspect_ratio="1:1",
        style_prompt=(
            "极简现代电商影棚视觉：干净纯白或极浅暖白背景，柔和均匀商业布光与克制自然落地投影，"
            "商品主体质感真实锐利、色彩准确；副图采用清爽网格留白与现代无衬线字体，信息层级克制易读，杜绝杂乱促销贴纸与廉价边框。"
        ),
        main_page_prompt=(
            "将商品主体完整居中呈现于干净纯白背景中，保留真实材质与轮廓细节，主体占画面约 75%~85%，"
            "清理原图中的所有中文文字、水印、贴纸与杂乱道具，不添加任何多余装饰文字。"
        ),
        secondary_page_prompt=(
            "参考当前原图的展示视角与核心功能意图，以统一的极简高转化风格重新美化构图与光影；"
            "彻底移除原图中文牛皮癣和杂乱元素，仅保留或提炼 1~2 处最关键的真实卖点短标签，使用草稿目标语言排版清晰。"
        ),
        sku_page_prompt=(
            "在纯白无缝影棚画布（#FFFFFF）上重新居中排布本页 SKU 无文字纯实物主图：彻底擦除原海报顶栏横幅、左侧卡片、底部灰框/竖分隔线与底部配件中文名；"
            "主机与配套工具按原有独立造型和分离摆放放大居中（严禁改款或粘连拼接），下方纯白无框整齐平铺全部标配配件各一件。"
        ),
        missing_sku_page_prompt=(
            "沿用整套极简白底主图视觉语言，基于所附商品基准参考图，精准生成当前指定 SKU 规格的独立主图。"
            "严格保留基准图中商品的结构、比例与真实材质，仅按「本页 SKU 规格与外观事实」准确呈现该规格对应的颜色、数量或配置组合，"
            "不混入其他 SKU 的颜色或不存在的配件，画面干净无多余装饰文字。"
        ),
        slots=[
            _slot("main", "纯白高转化主图", "main", "干净纯白背景下的商品正面标准主图，完整居中展示本体与标配配件，无文字、无水印、无多余道具。"),
            _slot("selling_point", "核心卖点概览", "selling_point", "以清爽留白信息图展示商品 2~3 个最核心的真实功能卖点，使用简短准确的目标语言标题与要点，突出主体。"),
            _slot("detail", "工艺与材质细节", "detail", "近景特写或局部放大视角展示单一完整商品的真实材质纹理、接口、做工与结构细节，配简短目标语言工艺说明，严禁把多张参考图拼成变形连体主体。"),
            _slot("scene", "真实使用场景", "scene", "明亮整洁的现代生活或工作场景图，自然呈现商品真实比例与使用方式，画面清爽不喧宾夺主。"),
            _slot("package", "规格结构与配件展示", "package", "整齐平铺或清晰陈列商品本体及真实标配组件，若有明确商品实物尺寸可简洁标注，严禁编造尺寸或赠品。"),
            _slot("material", "多角度形态展示", "material", "结合参考素材展示商品另一侧或关键使用状态，强化结构完整度与信任感，保持统一色调和光线。"),
        ],
    ),
    ImageStylePreset(
        id="yandex_vertical_info",
        name="俄语竖版卖点信息图",
        description="针对 Yandex / Ozon 竖屏浏览优化，浅灰纯白首图清晰识别，副图模块化卖点标签与局部放大，信息直给高点击。",
        builtin=True,
        platforms=["yandex", "ozon", "mercadolibre"],
        aspect_ratio="3:4",
        style_prompt=(
            "东欧/俄语电商高转化竖版视觉：首图使用干净纯白或极浅冷灰纯色背景与立体柔和棚拍光，竖构图主体突出；"
            "副图采用清晰的现代卡片式信息排版、高对比易读无衬线字体与简洁圆角图标色块，色彩克制统一，聚焦功能信任与细节展示。"
        ),
        main_page_prompt=(
            "纯商品无文字主图：竖版 3:4 画幅居中，干净纯白或极浅灰背景，商品按自然平放方向完整清晰展示（严禁旋转或倒立商品），"
            "光线通透、材质还原准确；彻底擦除原图全部中文文字、卖点图标、水印与复杂背景，画面不添加任何标题、卖点卡片、价格或贴纸。"
        ),
        secondary_page_prompt=(
            "参考当前原图的展示重点，重构为适合竖屏浏览的清晰电商信息图：保留真实商品形态与视角，"
            "去除所有中文文字与杂乱元素，用简短直观的目标语言主标 + 1~2 个要点卡片清晰表达该图卖点。"
        ),
        sku_page_prompt=(
            "在纯白无缝影棚（#FFFFFF）3:4 竖版画布上重新居中排布本页 SKU 无文字纯实物主图：彻底擦除原海报顶栏横幅、左侧文字卡、底部灰框/竖分隔线与底部配件中文名；"
            "主机与配套工具按原有独立造型和分离摆放放大居中（严禁改款或粘连拼接），下方纯白底面无框整齐平铺全部标配配件各一件。"
        ),
        missing_sku_page_prompt=(
            "沿用竖版干净首图风格，基于所附商品基准参考图，按指定 SKU 规格事实精准生成该规格的独立主图。"
            "严格保持商品轮廓、比例与工艺结构与基准图一致，准确表现目标 SKU 的颜色、件数或配置差异，不添加未证实的赠品或额外文字。"
        ),
        slots=[
            _slot("main", "竖版干净主图", "main", "竖版构图纯白/极浅灰干净主图，商品正面完整清晰居中，主体突出，无促销贴纸与杂乱背景。"),
            _slot("selling_point", "核心功能卖点", "selling_point", "竖版信息图排版，顶部清晰展示简短目标语言核心卖点标题，配合 2~3 个简洁图标要点，突出真实功能优势。"),
            _slot("detail", "细节放大信任图", "detail", "保持单一完整商品结构，围绕商品关键部位做局部放大特写与结构示意，清晰展示材质厚度、做工与耐用细节，文字简短准确，严禁把多视角参考图拼成变形连体主体。"),
            _slot("scene", "实际使用场景", "scene", "干净真实的日常使用场景，直白呈现商品使用动作与实际大小比例，画面节奏直接明快。"),
            _slot("package", "套装与规格清单", "package", "清晰展示实际发货包含的商品本体与标配配件（仅限商品资料确认内容），便于买家一眼核对内容。"),
            _slot("size", "结构比例参考", "size", "仅在商品资料有明确实物尺寸时简洁标注尺寸线；无明确尺寸时展示直观的正面/侧面结构与收纳形态。"),
        ],
    ),
    ImageStylePreset(
        id="studio_premium",
        name="柔和影棚高级质感",
        description="低饱和浅米灰/暖灰棚拍布光与柔和几何展台，突出材质肌理与品牌感，适合家居、个护、3C 配件与礼品。",
        builtin=True,
        platforms=["mercadolibre", "yandex", "ozon"],
        aspect_ratio="auto",
        style_prompt=(
            "低饱和高级棚拍视觉：微暖浅灰/柔白背景与柔和漫射侧光，精致自然投影与极简几何展台层次，"
            "强调真实材质纹理、金属/磨砂/织物光泽与高品味留白；文字克制优雅、字距舒展，绝无廉价促销感。"
        ),
        main_page_prompt=(
            "遵循平台主图干净浅色/纯白背景合规要求，用柔和商业棚拍布光提升商品立体感与高级质感，"
            "主体居中完整清晰，彻底去除原图中文文字与多余杂物，保持画面纯净高级。"
        ),
        secondary_page_prompt=(
            "保留当前原图的产品角度与表达主题，升级为柔和影棚质感画面：优化光影层次与材质细节，"
            "去除中文牛皮癣，仅用克制的极简目标语言标题点出核心质感或功能优势。"
        ),
        sku_page_prompt=(
            "以柔和棚拍质感在纯白无缝影棚画布（#FFFFFF）上重新居中排布本页 SKU 无文字纯实物主图：彻底擦除原海报顶栏横幅、左侧卡片、底部灰框/竖分隔线与底部配件中文名；"
            "主机与配套工具按原有独立造型和分离摆放放大居中（严禁改款或粘连拼接），下方纯白无框整齐平铺全部随盒配件各一件。"
        ),
        missing_sku_page_prompt=(
            "以柔和棚拍高级质感、干净浅白背景，基于基准参考图精准生成指定 SKU 规格的独立主图。"
            "忠实继承商品真实结构与精致材质，准确切换为目标 SKU 的真实颜色、数量或配置，不混入其他规格元素。"
        ),
        slots=[
            _slot("main", "棚拍质感主图", "main", "干净纯白/极浅中性背景下的精致棚拍主图，柔和自然投影凸显材质与轮廓，无多余文字和道具。"),
            _slot("material", "材质肌理特写", "material", "柔和侧光下的材质微距质感图，细腻展现表面工艺与高级触感，配一句克制的目标语言说明。"),
            _slot("selling_point", "极简卖点海报", "selling_point", "杂志感大留白布局，商品精致陈列于浅色几何展台，用简洁目标语言短句突出核心使用价值。"),
            _slot("detail", "核心结构细节", "detail", "保持单一完整商品结构，精准展示关键接口、按键、边角或内部结构设计，光影干净利落，严禁多视角拼接畸变。"),
            _slot("scene", "雅致生活场景", "scene", "明亮柔和的现代极简空间场景，自然融入商品日常使用状态，色调与整套保持高度一致。"),
            _slot("package", "精致陈列清单", "package", "浅色台面整齐俯拍或微斜拍商品本体与标配配件，强化礼盒感与品质信任。"),
        ],
    ),
    ImageStylePreset(
        id="lifestyle_scene",
        name="自然生活场景风",
        description="主图严守平台干净白底，副图强化真实居家/户外使用代入感与比例参照，提升买家场景共鸣。",
        builtin=True,
        platforms=["mercadolibre", "yandex", "ozon"],
        aspect_ratio="auto",
        style_prompt=(
            "自然真实生活场景视觉：主图保持平台合规的纯白/极浅干净背景；副图采用明亮自然窗光、真实居家/办公/户外环境，"
            "色彩自然通透不失真，商品主体始终清晰居视觉焦点，画面文字精简轻盈、不遮挡主体。"
        ),
        main_page_prompt=(
            "严格采用平台合规的纯白/极浅净色背景正面主图，光线明亮通透，商品主体完整清晰无文字杂物，"
            "为整套生活场景图建立清晰准确的产品认知基准。"
        ),
        secondary_page_prompt=(
            "参考当前原图的产品形态与功能意图，升级为明亮自然的真实生活使用场景，光影真实、商品比例准确，"
            "清理所有原图中文文字，配以简洁轻盈的目标语言短说明。"
        ),
        sku_page_prompt=(
            "在纯白无缝影棚画布（#FFFFFF）上以通透商业光重新居中排布本页 SKU 无文字纯实物主图：彻底擦除原海报顶栏横幅、左侧卡片、底部灰框/竖分隔线与底部配件中文名；"
            "主机与配套工具按原有独立造型和分离摆放放大居中（严禁改款或粘连拼接），下方纯白无框整齐平铺全部标配配件各一件。"
        ),
        missing_sku_page_prompt=(
            "干净浅白背景下的明亮清晰 SKU 独立主图，基于基准参考图并严格按指定 SKU 规格事实还原目标颜色、数量或套装配置，"
            "主体结构与比例保持完全真实一致。"
        ),
        slots=[
            _slot("main", "干净合规主图", "main", "纯白/极浅净色背景标准主图，商品主体居中完整清晰，无文字水印，作为全套产品外观基准。"),
            _slot("scene", "核心生活场景", "scene", "自然窗光下的典型居家/办公真实使用场景，一眼看懂商品如何融入日常并解决实际问题。"),
            _slot("selling_point", "场景化功能亮点", "selling_point", "在整洁场景中直观呈现核心功能优势，配合简短准确的目标语言卖点标注。"),
            _slot("detail", "近景实用细节", "detail", "保持单一完整商品结构，近景展示真实材质与贴心细节设计，光影自然清晰，严禁多视角拼接畸变。"),
            _slot("size", "真实比例与收纳", "size", "结合常见环境或自然手持/桌面参照展现真实大小比例与易收纳特点（不编造未提供数值）。"),
            _slot("package", "整洁实物陈列", "package", "明亮桌面整齐展示商品本体及标配随盒配件，强化收货预期透明度。"),
        ],
    ),
)

BUILTIN_PRESET_BY_ID: dict[str, ImageStylePreset] = {preset.id: preset for preset in BUILTIN_IMAGE_PRESETS}
_BUILTIN_NO_TEXT_PAGE_PROMPTS: frozenset[str] = frozenset(
    text
    for preset in BUILTIN_IMAGE_PRESETS
    for text in (
        preset.main_page_prompt.strip(),
        preset.sku_page_prompt.strip(),
        *(slot.prompt.strip() for slot in preset.slots if slot.role == "main"),
    )
    if text
)


@lru_cache(maxsize=1)
def _load_platform_presets() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(_PLATFORM_PRESETS_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def platform_image_rules(platform: str) -> dict[str, Any]:
    key = str(platform or "").strip().lower()
    entry = _load_platform_presets().get(key)
    if not isinstance(entry, dict):
        return {"platform": key, "display_name": key, "canvas": "", "main_image_rules": [], "secondary_image_style": []}
    return {
        "platform": key,
        "display_name": str(entry.get("display_name") or key),
        "canvas": str(entry.get("canvas") or ""),
        "main_image_rules": [str(item) for item in (entry.get("main_image_rules") or []) if str(item).strip()],
        "secondary_image_style": [str(item) for item in (entry.get("secondary_image_style") or []) if str(item).strip()],
    }


def normalize_image_presets_config(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    parsed = ImagePresetsConfiguration.model_validate(data)
    return parsed.model_dump()


def list_image_presets(app_config: dict[str, Any] | None = None, *, include_system_prompt: bool = False) -> dict[str, Any]:
    raw_cfg = (app_config or {}).get("image_presets")
    cfg = ImagePresetsConfiguration.model_validate(raw_cfg if isinstance(raw_cfg, dict) else {})
    overrides = {preset.id: preset for preset in cfg.custom_presets}

    merged: list[ImageStylePreset] = []
    for builtin in BUILTIN_IMAGE_PRESETS:
        if builtin.id in overrides:
            # 用户编辑内置预设时，保留 builtin=True 标记便于一键恢复默认。
            merged.append(overrides[builtin.id].model_copy(update={"builtin": True}))
        else:
            merged.append(builtin)
    for preset in cfg.custom_presets:
        if preset.id not in BUILTIN_PRESET_BY_ID:
            merged.append(preset.model_copy(update={"builtin": False}))

    valid_ids = {preset.id for preset in merged}
    defaults: dict[str, str] = {}
    for platform in ALLOWED_PRESET_PLATFORMS:
        chosen = cfg.default_preset_by_platform.get(platform) or DEFAULT_PRESET_BY_PLATFORM.get(platform) or "clean_white_ecom"
        defaults[platform] = chosen if chosen in valid_ids else "clean_white_ecom"

    payload: dict[str, Any] = {
        "default_preset_by_platform": defaults,
        "presets": [preset.model_dump() for preset in merged],
    }
    if include_system_prompt:
        payload["builtin_presets"] = [preset.model_dump() for preset in BUILTIN_IMAGE_PRESETS]
        payload["builtin_system_prompt"] = ai_prompt_templates.load_ai_use_case_prompt_pair("image.generate")["system"]
    return payload


def resolve_image_preset(
    app_config: dict[str, Any] | None = None,
    *,
    preset_id: str = "",
    platform: str = "",
) -> ImageStylePreset:
    view = list_image_presets(app_config)
    presets = {item["id"]: ImageStylePreset.model_validate(item) for item in view["presets"]}
    requested = str(preset_id or "").strip()
    if requested:
        if requested not in presets:
            raise ValueError(f"未找到指定的套图风格预设：{requested}")
        return presets[requested]
    platform_key = str(platform or "").strip().lower()
    default_id = view["default_preset_by_platform"].get(platform_key) or "clean_white_ecom"
    return presets.get(default_id) or BUILTIN_IMAGE_PRESETS[0]


_LANGUAGE_DISPLAY_NAMES: dict[str, str] = {
    "ru": "俄语",
    "es": "西班牙语",
    "pt": "葡萄牙语",
    "en": "英语",
    "fr": "法语",
    "de": "德语",
    "it": "意大利语",
    "ja": "日语",
    "ko": "韩语",
    "zh": "中文",
}
_PLATFORM_DEFAULT_LANGUAGE_NAMES: dict[str, str] = {
    "yandex": "俄语",
    "ozon": "俄语",
    "mercadolibre": "西班牙语",
}


def human_target_language(language: str, platform: str = "") -> str:
    """将 BCP-47 语言代码转为自然语言名称，避免模型把 ru-RU/es-MX 等代号印进图片。"""
    raw = str(language or "").strip()
    if raw:
        primary = raw.replace("_", "-").split("-", 1)[0].lower()
        if primary in _LANGUAGE_DISPLAY_NAMES:
            return _LANGUAGE_DISPLAY_NAMES[primary]
        return raw
    return _PLATFORM_DEFAULT_LANGUAGE_NAMES.get(str(platform or "").strip().lower(), "")


def builtin_system_prompt() -> str:
    return ai_prompt_templates.load_ai_use_case_prompt_pair("image.generate")["system"]


def _style_for_page(style: str, *, no_text_page: bool) -> str:
    cleaned = style.strip()
    if not no_text_page or not cleaned:
        return cleaned
    for marker in ("；副图", ";副图", "；文字", ";文字"):
        idx = cleaned.find(marker)
        if idx > 0:
            cleaned = cleaned[:idx].rstrip("；;，, ") + "。"
            break
    return cleaned


def _canvas_aspect_ratio(canvas: str) -> str:
    text = str(canvas or "").strip().lower()
    if "x" not in text:
        return ""
    left, right = text.split("x", 1)
    if not (left.isdigit() and right.isdigit()):
        return ""
    w, h = int(left), int(right)
    if w <= 0 or h <= 0:
        return ""
    divisor = math.gcd(w, h)
    return f"{w // divisor}:{h // divisor}"


def _adapt_rules_for_aspect_ratio(rules_list: list[str], *, override_canvas: bool) -> list[str]:
    if not override_canvas:
        return list(rules_list)
    adapted: list[str] = []
    for item in rules_list:
        cleaned = (
            item.replace("仅画幅为竖版，", "")
            .replace("主图采用竖版 3:4 画幅，", "主图")
            .replace("适合竖版浏览，", "")
            .replace("适合移动端竖屏信息图浏览，", "")
            .strip()
        )
        if cleaned:
            adapted.append(cleaned)
    return adapted


def _adapt_main_rules_for_text(rules: list[str], *, allow_main_image_text: bool) -> list[str]:
    if not allow_main_image_text:
        return rules
    adapted: list[str] = []
    for raw in rules:
        text = str(raw or "").strip()
        if not text:
            continue
        if any(token in text for token in ("无文字主图", "纯商品无文字", "不添加标题", "无任何文字")):
            continue
        adapted.append(text)
    adapted.append(
        "当前模板已开启「允许主图增加文案」：须先完整清晰展示全部实物，再在边角或清爽留白处叠加简洁的目标语言组合/件数信息，不得遮挡主体，严禁价格促销贴纸、水印、边框、平台 Logo 与中文残留"
    )
    return adapted


def compose_generation_prompt(
    *,
    platform: str,
    target_language: str,
    style: str,
    page_role: str,
    page_title: str,
    page_prompt: str,
    purpose: str,
    visual_facts_json: str,
    user_prompt: str = "",
    aspect_ratio: str = "auto",
    visual_description: str = "",
    no_text_page: bool = False,
    allow_main_image_text: bool = False,
    is_bundle_sku: bool = False,
) -> str:
    """三层提示词合成：内置 SysPrompt + 平台规则 → 预设/方案风格与本页指令 → 用户补充/覆写。"""
    rules = platform_image_rules(platform)
    language_name = human_target_language(target_language, platform)
    effective_ratio = str(aspect_ratio or "").strip()
    explicit_ratio = effective_ratio if effective_ratio and effective_ratio != "auto" else ""
    canvas_ratio = _canvas_aspect_ratio(rules["canvas"])
    override_canvas = bool(explicit_ratio and canvas_ratio and explicit_ratio != canvas_ratio)

    rule_lines: list[str] = []
    if rules["display_name"]:
        canvas_note = f"（参考画幅 {rules['canvas']}）" if (rules["canvas"] and not override_canvas) else ""
        if no_text_page:
            text_clause = "纯实物无文字主图"
        else:
            text_clause = (
                f"图片上图目标语言：{language_name}（画面全部可读文字使用自然{language_name}，严禁印出语言代码或残留中文）"
                if language_name
                else "图片上图目标语言：沿用草稿目标语言（严禁印出语言代码或残留中文）"
            )
        rule_lines.append(f"目标平台：{rules['display_name']}{canvas_note}；{text_clause}")
    if page_role == "main" and rules["main_image_rules"]:
        main_rules = _adapt_rules_for_aspect_ratio(rules["main_image_rules"], override_canvas=override_canvas)
        main_rules = _adapt_main_rules_for_text(main_rules, allow_main_image_text=allow_main_image_text)
        rule_lines.append("平台主图合规规则：" + "；".join(main_rules))
    elif page_role == "main" and allow_main_image_text:
        rule_lines.append("平台主图合规规则：" + "；".join(_adapt_main_rules_for_text([], allow_main_image_text=True)))
    elif page_role != "main" and rules["secondary_image_style"]:
        sec_rules = _adapt_rules_for_aspect_ratio(rules["secondary_image_style"], override_canvas=override_canvas)
        rule_lines.append("平台副图风格规则：" + "；".join(sec_rules))
    if explicit_ratio:
        rule_lines.append(f"期望画面比例：{explicit_ratio}")

    effective_style = _style_for_page(style, no_text_page=no_text_page)
    if no_text_page:
        # 无文字主图与 SKU 主图采用极简直达提示词（~280 字），不灌入冗余中文属性 JSON 与多层重复红线，
        # 既锁定纯白无缝背景（#FFFFFF），又避免稀释去字注意力或诱发模型将中文规格/灰框带入成品图。
        platform_header = ""
        if rules["display_name"]:
            canvas_note = f"（参考画幅 {rules['canvas']}）" if (rules["canvas"] and not override_canvas) else ""
            platform_header = f"目标平台：{rules['display_name']}{canvas_note}；纯实物无文字主图"
        if explicit_ratio:
            platform_header = (f"{platform_header}；" if platform_header else "") + f"期望画面比例：{explicit_ratio}"
        ratio_phrase = (
            f"{explicit_ratio} 竖版"
            if explicit_ratio in {"2:3", "3:4", "4:5", "9:16"}
            else explicit_ratio
        )
        lead = f"重绘为一张干净的{f' {ratio_phrase} ' if ratio_phrase else ' '}纯白底（#FFFFFF）电商纯实物无文字主图。"
        if is_bundle_sku:
            item_rule = (
                "2. 本页为组合打包 SKU 主图：必须严格按照下方组合清单与参考图，将全部包含的子 SKU 按精确数量同时完整摆放在同一画面中"
                "（例如 2 件装必须清晰画出 2 个独立实物，混搭套装必须把每个子件都完整呈现），比例自然协调、层次清晰、不重叠遮挡、"
                "严禁漏画任何子件或多余重复，严禁旋转或倒立商品。"
            )
        else:
            item_rule = (
                "2. 将原图核心商品主机与配套主工具按原有独立外观、朝向与分离摆放关系居中放大，严禁旋转或倒立商品，"
                "严禁改变工具款式或把悬浮表盘/工具与机身粘连拼接；下方纯白底面无框、无文字整齐平铺全部随盒配件，"
                "每件外观与数量严格忠实原图（仅出现一次，不漏件、不重复多画）。"
            )
        compact_rules = (
            f"{lead}\n"
            "1. 纯白无缝影棚背景（#FFFFFF），柔和棚拍光与轻微自然落地影；彻底抹除画面全部文字、底部配件中文名称、标题横幅、参数卡片、标尺、灰底框与竖分隔线（仅保留实物机身自带印字，不把规格名或提示词印进画面）。\n"
            f"{item_rule}"
        )
        sections = [platform_header, compact_rules]
        if visual_description.strip() or is_bundle_sku:
            # 缺图/组合 SKU 合成需要规格外观与件数事实，单独保留精简事实 JSON。
            sections.append(f"【商品视觉事实】\n{visual_facts_json}")
        elif page_prompt.strip():
            cleaned_page_prompt = page_prompt.strip()
            if cleaned_page_prompt not in _BUILTIN_NO_TEXT_PAGE_PROMPTS:
                sections.append(f"构图补充：{cleaned_page_prompt}")
        sections = [section for section in sections if section]
    else:
        effective_page_prompt = page_prompt.strip()
        if page_role == "main" and allow_main_image_text:
            if is_bundle_sku:
                effective_page_prompt = (
                    "在干净电商画布上居中清晰合拍组合套装的全部子 SKU（按清单精确数量完整展示每一件实物，比例自然、不遮挡、不漏件、不多画）。"
                    "在此基础上，于画面边角或留白区叠加简洁、易读的目标语言组合标注（例如总件数/「1+1」/「×2」及简短包含项标签），"
                    "彻底清除原图中文文字与杂乱边框。"
                )
            elif effective_page_prompt in _BUILTIN_NO_TEXT_PAGE_PROMPTS:
                effective_page_prompt = (
                    "彻底清除原图中文文字与杂乱边框，突出完整清晰的主体实物；"
                    "当前模板已开启主图文案，可在留白处添加简洁克制的目标语言核心标注，不遮挡主体。"
                )
        sections = [
            "【系统规则（内置 SysPrompt）】\n" + builtin_system_prompt(),
            "【平台与画幅规范】\n" + "\n".join(rule_lines),
            f"【精简商品视觉事实】\n{visual_facts_json}",
            f"【统一视觉风格】\n{effective_style}",
            f"【本页任务与构图】\n{purpose}\n本页用途：{page_role}；名称：{page_title}\n本页设计：{effective_page_prompt}",
        ]
    if visual_description.strip():
        header = (
            "【组合 SKU 完整组成与参考图对应关系（必须按精确数量全部画入同一画面）】\n"
            if is_bundle_sku
            else "【缺图 SKU 真实外观与规格描述（必须严格还原，不得混入其他规格）】\n"
        )
        sections.append(header + visual_description.strip())
    if user_prompt.strip():
        sections.append(
            "【用户补充/修改要求（视觉风格与版式优先级高于默认预设，不可违背商品事实与平台合规红线）】\n"
            + user_prompt.strip()
        )
    return "\n\n".join(sections)


__all__ = [
    "BUILTIN_IMAGE_PRESETS",
    "BUILTIN_PRESET_BY_ID",
    "DEFAULT_PRESET_BY_PLATFORM",
    "builtin_system_prompt",
    "compose_generation_prompt",
    "human_target_language",
    "list_image_presets",
    "normalize_image_presets_config",
    "platform_image_rules",
    "resolve_image_preset",
]
