"""组合 SKU 生图模板主图文案开关、多子图保序合拍与文案清单注入回归。"""

from __future__ import annotations

from erp_web.schemas.image_presets import ImagePresetsConfiguration
from erp_web.schemas.image_sets import ImageSetPage, ImageSetPlan
from erp_web.services import copy_service, image_preset_service, image_set_service, image_translate_service

_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _write_img(tmp_path, name: str, tag: bytes) -> str:
    p = tmp_path / name
    p.write_bytes(_PNG_1X1 + tag)
    return str(p)


def test_image_preset_allow_main_image_text_defaults_false_and_compat():
    raw_legacy = {
        "default_preset_by_platform": {"yandex": "custom_1"},
        "custom_presets": [
            {
                "id": "custom_1",
                "name": "旧模板",
                "platforms": ["yandex"],
                "style_prompt": "干净电商风格",
                "main_page_prompt": "干净主图",
                "secondary_page_prompt": "副图",
                "sku_page_prompt": "规格主图",
                "missing_sku_page_prompt": "缺图合成",
                "slots": [
                    {"key": "main", "title": "主图", "role": "main", "prompt": "主图"},
                    {"key": "d1", "title": "详情", "role": "detail", "prompt": "详情"},
                ],
            }
        ],
    }
    cfg = ImagePresetsConfiguration.model_validate(raw_legacy)
    assert cfg.custom_presets[0].allow_main_image_text is False
    assert all(p.allow_main_image_text is False for p in image_preset_service.BUILTIN_IMAGE_PRESETS)


def test_select_source_images_preserves_requested_order(tmp_path):
    p1 = _write_img(tmp_path, "a.png", b"a")
    p2 = _write_img(tmp_path, "b.png", b"b")
    p3 = _write_img(tmp_path, "c.png", b"c")
    product = {
        "source": {
            "image_pool": [
                {"id": "img-1", "path": p1, "url": "https://e.test/1.png"},
                {"id": "img-2", "path": p2, "url": "https://e.test/2.png"},
                {"id": "img-3", "path": p3, "url": "https://e.test/3.png"},
            ]
        }
    }
    picked = image_translate_service.select_source_images(product, ["img-3", "img-1", "img-2"])
    assert [item["id"] for item in picked] == ["img-3", "img-1", "img-2"]


def test_bundle_sku_image_inspection_multi_refs_and_no_dedup(tmp_path):
    paths = [_write_img(tmp_path, f"s{i}.png", f"tag{i}".encode()) for i in range(4)]
    pool = [{"id": f"img-{i}", "path": paths[i], "url": f"https://e.test/{i}.png", "is_sku": True} for i in range(4)]
    product = {
        "product_id": "p1",
        "name": "收纳盒",
        "source": {"title": "收纳盒", "image_pool": pool},
        "sku_items": [
            {"id": "s0", "name": "红色", "options": {"颜色": "红"}, "image_asset_id": "img-0", "active": True},
            {"id": "s1", "name": "蓝色", "options": {"颜色": "蓝"}, "image_asset_id": "img-1", "active": True},
            {"id": "s2", "name": "绿色", "options": {"颜色": "绿"}, "image_asset_id": "img-2", "active": True},
            {"id": "s3", "name": "黄色", "options": {"颜色": "黄"}, "image_asset_id": "img-3", "active": True},
            {
                "id": "b-double",
                "name": "红色2件装",
                "image_asset_id": "",
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 2}],
            },
            {
                "id": "b-four",
                "name": "四色套装",
                "image_asset_id": "",
                "active": True,
                "bundle_components": [
                    {"sku_id": "s3", "quantity": 1},
                    {"sku_id": "s1", "quantity": 1},
                    {"sku_id": "s0", "quantity": 2},
                    {"sku_id": "s2", "quantity": 1},
                ],
            },
            {
                "id": "b-bound-same",
                "name": "红2件(已绑红图)",
                "image_asset_id": "img-0",
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 2}],
            },
        ],
    }
    draft = {
        "draft_id": "d1",
        "platform": "yandex",
        "language": "ru",
        "sku_items": [
            {"sku_id": "s0", "selected": True, "sku": "S0"},
            {"sku_id": "b-double", "selected": True, "sku": "B2"},
            {"sku_id": "b-four", "selected": True, "sku": "B4"},
            {"sku_id": "b-bound-same", "selected": True, "sku": "BB"},
        ],
    }

    # 已绑同原图的组合 SKU 绝不与单品合并
    targets = image_set_service.sku_image_targets(product, draft, ["s0", "b-bound-same"], app_dir=tmp_path)
    assert len(targets) == 2

    # 缺图检查：四色套装自动收集 4 张保序子图，不截断为 2 张
    insp = image_set_service.inspect_draft_sku_images(tmp_path, product, draft)
    by_sku = {g["sku_ids"][0]: g for g in insp["missing_with_facts"]}
    assert by_sku["b-four"]["candidate_reference_ids"] == ["img-3", "img-1", "img-0", "img-2"]
    assert by_sku["b-four"]["is_bundle"] is True
    assert "参考图1 对应「黄色（颜色:黄）」× 1 件" in by_sku["b-four"]["auto_description"]
    assert by_sku["b-double"]["candidate_reference_ids"] == ["img-0"]
    assert "× 2 件" in by_sku["b-double"]["auto_description"]

    # 构建套图方案透传 allow_main_image_text 且 4 张参考图全部保留
    cfg = {
        "image_presets": {
            "default_preset_by_platform": {"yandex": "bundle_text_on"},
            "custom_presets": [
                {
                    **image_preset_service.BUILTIN_IMAGE_PRESETS[0].model_dump(),
                    "id": "bundle_text_on",
                    "builtin": False,
                    "allow_main_image_text": True,
                }
            ],
        }
    }
    plan = image_set_service.build_preset_image_set(
        app_dir=tmp_path,
        config=cfg,
        product=product,
        draft=draft,
        sources=[],
        sku_ids=["s0", "b-double", "b-four"],
        preset_id="bundle_text_on",
    )
    assert plan.allow_main_image_text is True
    four_page = next(p for p in plan.pages if p.sku_ids == ["b-four"])
    assert four_page.source_image_ids == ["img-3", "img-1", "img-0", "img-2"]


def test_identical_bundle_skus_deduplicate_into_single_synthesized_page(tmp_path):
    p0 = _write_img(tmp_path, "r.png", b"red-bytes")
    product = {
        "product_id": "p-dedup",
        "source": {"title": "收纳盒", "image_pool": [{"id": "img-0", "path": str(p0), "status": "ready"}]},
        "sku_items": [
            {"id": "s0", "name": "红色", "options": {"颜色": "红"}, "image_asset_id": "img-0", "active": True},
            {
                "id": "b-double-a",
                "name": "红色2件装A",
                "image_asset_id": "",
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 2}],
            },
            {
                "id": "b-double-b",
                "name": "红色2件装B",
                "image_asset_id": "",
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 2}],
            },
        ],
    }
    draft = {
        "draft_id": "d-dedup",
        "platform": "yandex",
        "language": "ru",
        "sku_items": [
            {"sku_id": "b-double-a", "selected": True, "sku": "B2A"},
            {"sku_id": "b-double-b", "selected": True, "sku": "B2B"},
        ],
    }
    insp = image_set_service.inspect_draft_sku_images(tmp_path, product, draft)
    assert len(insp["missing_with_facts"]) == 1
    assert insp["missing_with_facts"][0]["sku_ids"] == ["b-double-a", "b-double-b"]

    plan = image_set_service.build_preset_image_set(
        app_dir=tmp_path,
        config={},
        product=product,
        draft=draft,
        sources=[],
        sku_ids=["b-double-a", "b-double-b"],
    )
    sku_pages = [p for p in plan.pages if p.scope == "sku"]
    assert len(sku_pages) == 1
    assert sku_pages[0].sku_ids == ["b-double-a", "b-double-b"]


def test_generate_page_prompt_respects_allow_main_image_text(tmp_path, monkeypatch):
    p0 = _write_img(tmp_path, "r.png", b"r")
    p1 = _write_img(tmp_path, "b.png", b"b")
    product = {
        "product_id": "p1",
        "name": "马克杯",
        "source": {
            "title": "马克杯",
            "image_pool": [
                {"id": "img-0", "path": p0, "url": "https://e.test/0.png"},
                {"id": "img-1", "path": p1, "url": "https://e.test/1.png"},
            ],
        },
        "sku_items": [
            {"id": "s0", "name": "红杯", "image_asset_id": "img-0", "active": True},
            {"id": "s1", "name": "蓝杯", "image_asset_id": "img-1", "active": True},
            {
                "id": "b1",
                "name": "红蓝对杯",
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 1}, {"sku_id": "s1", "quantity": 1}],
            },
        ],
    }
    draft = {"draft_id": "d1", "platform": "yandex", "language": "ru", "sku_items": [{"sku_id": "b1", "selected": True}]}
    page = ImageSetPage(
        key="sku_syn_b1",
        title="组合 SKU 合成图 · 红蓝对杯",
        role="main",
        scope="sku",
        sku_ids=["b1"],
        source_image_ids=["img-0", "img-1"],
        sku_source_mode="synthesized",
        visual_description="参考图1 对应红杯×1；参考图2 对应蓝杯×1",
        prompt="纯白无文字主图",
    )
    captured = []

    def fake_edit(app_dir, prod, cfg, **kwargs):
        captured.append(kwargs)
        return {"ok": True, "imagePoolItems": [{"id": "out-1", "raw": {}}]}

    monkeypatch.setattr(image_translate_service, "edit_images", fake_edit)

    # 关开关：纯实物无文字 + 完整合拍两件
    plan_off = ImageSetPlan(style="极简", pages=[page], allow_main_image_text=False)
    image_set_service.generate_page(app_dir=tmp_path, config={}, product=product, draft=draft, plan=plan_off, page=page)
    assert "纯实物无文字主图" in captured[-1]["prompt"]
    assert "全部包含的子 SKU 按精确数量同时完整摆放" in captured[-1]["prompt"]

    # 开开关：允许主图增加目标语言组合标注，且不冲突
    plan_on = ImageSetPlan(style="极简", pages=[page], allow_main_image_text=True)
    image_set_service.generate_page(app_dir=tmp_path, config={}, product=product, draft=draft, plan=plan_on, page=page)
    prompt_on = captured[-1]["prompt"]
    assert "允许主图增加文案" in prompt_on
    assert "目标语言组合标注" in prompt_on
    assert "纯商品无文字主图" not in prompt_on


def test_copy_product_summary_includes_bundle_items_and_selection_mix():
    product = {
        "name": "马克杯",
        "sku_items": [
            {"id": "s0", "name": "红杯", "options": {"颜色": "红"}, "active": True},
            {"id": "s1", "name": "蓝杯", "options": {"颜色": "蓝"}, "active": True},
            {
                "id": "b1",
                "name": "红蓝对杯",
                "options": {"套装": "2只装"},
                "active": True,
                "bundle_components": [{"sku_id": "s0", "quantity": 1}, {"sku_id": "s1", "quantity": 1}],
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "d1",
                "sku_items": [
                    {"sku_id": "s0", "selected": True},
                    {"sku_id": "b1", "selected": True},
                ],
            },
            "ozon": {
                "draft_id": "d2",
                "sku_items": [
                    {"sku_id": "b1", "selected": True},
                ],
            },
        },
    }
    mixed = copy_service.product_summary(product, target_market="yandex")
    assert '"SKU selection mix": "mixed_single_and_bundle"' in mixed
    assert '"is_bundle": true' in mixed
    assert '"total_units": 2' in mixed
    assert '"红杯"' in mixed and '"蓝杯"' in mixed
    # 组合 SKU 的内部备注名与手动组合 options 不透传给文案模型
    assert '"红蓝对杯"' not in mixed
    assert '"2只装"' not in mixed

    only = copy_service.product_summary(product, target_market="ozon")
    assert '"SKU selection mix": "bundle_only"' in only
    assert '"红蓝对杯"' not in only
