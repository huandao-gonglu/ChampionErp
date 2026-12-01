"""套图视觉风格预设、三层提示词合成、共用查询与参考图压缩优化回归。"""

from __future__ import annotations

from io import BytesIO

from PIL import Image
import pytest

from erp_web.business_query_composition import build_business_data_catalog
from erp_web.context import get_context
from erp_web.facades import image_facade
from erp_web.services import image_input_optimizer, image_preset_service


def test_builtin_presets_platform_rules_and_three_layer_prompt():
    view = image_preset_service.list_image_presets({}, include_system_prompt=True)
    preset_ids = [item["id"] for item in view["presets"]]
    assert {"clean_white_ecom", "yandex_vertical_info", "studio_premium", "lifestyle_scene"} <= set(preset_ids)
    assert view["default_preset_by_platform"]["mercadolibre"] == "clean_white_ecom"
    assert view["default_preset_by_platform"]["yandex"] == "yandex_vertical_info"
    assert view["default_preset_by_platform"]["ozon"] == "yandex_vertical_info"
    assert all(item["default_common_strategy"] == "preset_slots" for item in view["presets"])
    assert "商品事实红线" in view["builtin_system_prompt"]
    assert {item["id"] for item in view["builtin_presets"]} == {"clean_white_ecom", "yandex_vertical_info", "studio_premium", "lifestyle_scene"}

    # 修改内置预设后，builtin_presets 仍保留未改动原始定义供前端「恢复内置默认」使用。
    modified_view = image_preset_service.list_image_presets(
        {"image_presets": {"custom_presets": [{**view["presets"][0], "style_prompt": "用户临时修改风格"}]}},
        include_system_prompt=True,
    )
    assert modified_view["presets"][0]["style_prompt"] == "用户临时修改风格"
    assert modified_view["builtin_presets"][0]["style_prompt"] != "用户临时修改风格"

    ozon_rules = image_preset_service.platform_image_rules("ozon")
    assert ozon_rules["canvas"] == "900x1200"
    assert ozon_rules["main_image_rules"]

    preset = image_preset_service.resolve_image_preset({}, platform="yandex")
    assert preset.id == "yandex_vertical_info"

    prompt = image_preset_service.compose_generation_prompt(
        platform="ozon",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="SKU 合成图 · 黑色 2个装",
        page_prompt=preset.missing_sku_page_prompt,
        purpose="缺图 SKU 合成",
        visual_facts_json='{"商品名称":"收纳盒"}',
        user_prompt="整体偏暖米灰影棚光，去掉所有文字",
        aspect_ratio="3:4",
        visual_description="目标规格：黑色 2 个装，磨砂表面。",
    )
    assert "【系统规则（内置 SysPrompt）】" in prompt
    assert "Ozon Russia" in prompt
    assert "图片上图目标语言：俄语" in prompt
    assert "图片上图目标语言：ru-RU" not in prompt
    assert "期望画面比例：3:4" in prompt
    assert "【缺图 SKU 真实外观与规格描述" in prompt
    assert "目标规格：黑色 2 个装" in prompt
    assert "【用户补充/修改要求" in prompt
    assert "整体偏暖米灰影棚光" in prompt
    assert image_preset_service.human_target_language("ru-RU", "yandex") == "俄语"
    assert image_preset_service.human_target_language("es-MX", "mercadolibre") == "西班牙语"
    assert image_preset_service.human_target_language("", "ozon") == "俄语"
    assert all("彻底擦除" in p.sku_page_prompt and "无文字" in p.sku_page_prompt and "海报" in p.sku_page_prompt for p in image_preset_service.BUILTIN_IMAGE_PRESETS)

    no_text_prompt = image_preset_service.compose_generation_prompt(
        platform="yandex",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="商品主图",
        page_prompt=preset.main_page_prompt,
        purpose="纯商品无文字主图",
        visual_facts_json='{"商品名称":"千斤顶"}',
        aspect_ratio="3:4",
        no_text_page=True,
    )
    assert "纯实物无文字主图" in no_text_prompt
    assert "图片上图目标语言" not in no_text_prompt
    assert "副图采用" not in no_text_prompt
    assert "严禁旋转或倒立" in no_text_prompt


def test_save_custom_image_preset_and_read_via_shared_business_query(app_dir):
    context = get_context()
    existing = image_preset_service.list_image_presets(context.config.load_app_config())
    custom = {
        **existing["presets"][0],
        "id": "brand_minimal_warm",
        "name": "品牌暖白定制风",
        "builtin": False,
        "style_prompt": "品牌专属暖白极简影棚光，柔和自然阴影。",
    }
    saved, status = image_facade.save_image_presets_payload({
        "default_preset_by_platform": {"mercadolibre": "brand_minimal_warm", "ozon": "yandex_vertical_info"},
        "custom_presets": [custom],
    })
    assert status == 200 and saved["ok"]
    assert saved["default_preset_by_platform"]["mercadolibre"] == "brand_minimal_warm"
    assert any(item["id"] == "brand_minimal_warm" for item in saved["presets"])

    # 通用 app_config 客户端保存不能覆盖受保护的 image_presets。
    context.config.save_client_app_config({"image_presets": {"default_preset_by_platform": {}, "custom_presets": []}})
    reloaded = context.config.image_presets_view()
    assert reloaded["default_preset_by_platform"]["mercadolibre"] == "brand_minimal_warm"

    # 共用 BusinessQuery 与页面读取一致。
    from erp_web.schemas.business_data import DataReadRequest
    catalog = build_business_data_catalog(context)
    query_data = catalog.read(DataReadRequest(resource="settings.image_presets"))
    assert any(item["id"] == "brand_minimal_warm" for item in query_data.data)

    # 无效槽位（非 main 开头）被明确拒绝。
    bad = {**custom, "id": "bad_slots", "slots": [
        {"key": "a", "title": "细节", "role": "detail", "prompt": "细节"},
        {"key": "b", "title": "场景", "role": "scene", "prompt": "场景"},
    ]}
    error_payload, bad_status = image_facade.save_image_presets_payload({"custom_presets": [bad]})
    assert bad_status == 400 and not error_payload["ok"]


def test_reference_image_optimizer_shrinks_large_rgba_and_preserves_original_and_small_files(tmp_path):
    # 1. 小尺寸紧凑图原样直通。
    small_path = tmp_path / "small.png"
    small_buf = BytesIO()
    Image.new("RGB", (64, 64), "red").save(small_buf, "PNG")
    small_raw = small_buf.getvalue()
    small_path.write_bytes(small_raw)
    out_small, mime_small = image_input_optimizer.optimize_reference_image(small_path)
    assert out_small == small_raw and mime_small == "image/png"

    # 2. 超大透明 PNG 自动缩放至 <= 1280 并白底合成 JPEG，磁盘无损原图不变。
    large_path = tmp_path / "large.png"
    large_img = Image.new("RGBA", (2560, 1920), (20, 80, 180, 128))
    large_img.save(large_path, "PNG")
    original_bytes = large_path.read_bytes()
    out_large, mime_large = image_input_optimizer.optimize_reference_image(large_path)
    assert mime_large == "image/jpeg"
    with Image.open(BytesIO(out_large)) as decoded:
        assert max(decoded.size) == 1280
        assert decoded.mode == "RGB"
    assert large_path.read_bytes() == original_bytes

    with pytest.raises(ValueError, match="不存在"):
        image_input_optimizer.optimize_reference_image(tmp_path / "missing.png")


def test_yandex_square_aspect_ratio_removes_vertical_canvas_contradiction():
    preset = image_preset_service.resolve_image_preset({}, preset_id="clean_white_ecom", platform="yandex")
    square_prompt = image_preset_service.compose_generation_prompt(
        platform="yandex",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="SKU · ZSY01-千斤顶+扳手",
        page_prompt=preset.sku_page_prompt,
        purpose="重排 SKU 实物主图",
        visual_facts_json='{"商品名称":"电动千斤顶","SKU":{"名称":"ZSY01-千斤顶+扳手"}}',
        aspect_ratio="1:1",
        no_text_page=True,
    )
    assert "期望画面比例：1:1" in square_prompt
    assert "1500x2000" not in square_prompt
    assert "仅画幅为竖版" not in square_prompt
    assert "严禁旋转或倒立" in square_prompt

    vertical_prompt = image_preset_service.compose_generation_prompt(
        platform="yandex",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="主图",
        page_prompt=preset.main_page_prompt,
        purpose="纯实物主图",
        visual_facts_json='{"商品名称":"电动千斤顶"}',
        aspect_ratio="3:4",
        no_text_page=True,
    )
    assert "1500x2000" in vertical_prompt
    assert "期望画面比例：3:4" in vertical_prompt
    assert "3:4 竖版" in vertical_prompt
    assert "#FFFFFF" in vertical_prompt
    assert "商品视觉事实" not in square_prompt
    assert "商品视觉事实" not in vertical_prompt
    assert len(square_prompt) < 420

    # 缺图 SKU 合成即使无文字也保留精简规格视觉事实；自定义构图指令会保留。
    synth_prompt = image_preset_service.compose_generation_prompt(
        platform="yandex",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="SKU · 黑色2件装",
        page_prompt=preset.missing_sku_page_prompt,
        purpose="缺图 SKU 合成",
        visual_facts_json='{"商品名称":"收纳盒"}',
        aspect_ratio="3:4",
        visual_description="黑色磨砂 2 件装",
        no_text_page=True,
    )
    assert "【商品视觉事实】" in synth_prompt
    assert "黑色磨砂 2 件装" in synth_prompt

    custom_no_text = image_preset_service.compose_generation_prompt(
        platform="yandex",
        target_language="ru-RU",
        style=preset.style_prompt,
        page_role="main",
        page_title="自定义主图",
        page_prompt="俯拍 45 度展示商品与配件",
        purpose="自定义主图",
        visual_facts_json='{"商品名称":"收纳盒"}',
        aspect_ratio="1:1",
        no_text_page=True,
    )
    assert "构图补充：俯拍 45 度展示商品与配件" in custom_no_text


def test_expand_clean_studio_image_to_square_expands_bright_portrait_and_skips_dark_scenes():
    # 1. 干净亮白/微浅灰影棚 3:4 竖图无缝扩为 1:1 方图，无裁切且尺寸对齐高度。
    portrait = Image.new("RGB", (60, 80), (252, 252, 254))
    for y in range(20, 60):
        for x in range(15, 45):
            portrait.putpixel((x, y), (240, 90, 20))
    buf = BytesIO()
    portrait.save(buf, format="PNG")
    out_bytes, w, h, expanded = image_input_optimizer.expand_clean_studio_image_to_square(
        buf.getvalue(), mime="image/png",
    )
    assert expanded is True and (w, h) == (80, 80)
    with Image.open(BytesIO(out_bytes)) as opened:
        assert opened.size == (80, 80)
        assert opened.getpixel((0, 40))[0] >= 250
        assert opened.getpixel((40, 40)) == (240, 90, 20)

    # 2. 深色/复杂场景图不强行加白边，原样返回。
    dark = Image.new("RGB", (60, 80), (30, 40, 55))
    dark_buf = BytesIO()
    dark.save(dark_buf, format="PNG")
    raw_dark = dark_buf.getvalue()
    out_dark, dw, dh, dark_expanded = image_input_optimizer.expand_clean_studio_image_to_square(
        raw_dark, mime="image/png",
    )
    assert dark_expanded is False and (dw, dh) == (60, 80) and out_dark == raw_dark

    # 3. 已是 1:1 方图原样返回。
    square = Image.new("RGB", (64, 64), (255, 255, 255))
    sq_buf = BytesIO()
    square.save(sq_buf, format="PNG")
    raw_sq = sq_buf.getvalue()
    out_sq, sw, sh, sq_expanded = image_input_optimizer.expand_clean_studio_image_to_square(
        raw_sq, mime="image/png",
    )
    assert sq_expanded is False and (sw, sh) == (64, 64) and out_sq == raw_sq
