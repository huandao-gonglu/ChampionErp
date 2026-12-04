"""套图：预设直出、主 AI 规划、缺图 SKU 分类/补画、整组参考、批次恢复与共用图隔离。"""

from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest
from pydantic_ai.providers import Provider

from erp_web.context import get_context
from erp_web.facades import image_facade
from erp_web.schemas.image_sets import CustomImageSetPageSpec, ImageSetPlan, SkuVisualSpec
from erp_web.schemas.requests import RequestValidationError, validate_request_payload
from erp_web.services import ai_direct_request_service, ai_model_probe_service, image_media_service, image_set_service, image_translate_service
from erp_web.services.ai_pydantic_image_model import OpenAIImagesModel
from tests.test_ai_direct_request_service import _binding
from tests.test_draft_image_workbench import finish, seeded


def setup_sources(app_dir, *, ambiguous_missing_sku: bool = False):
    config_store = get_context().config
    config = config_store.load_app_config()
    config["ai_models"] = [*config.get("ai_models", []), {
        "id": "vision-test", "provider_id": "openai", "model": "vision-test",
        "capabilities": ["chat", "json", "image_understanding", "image_edit"],
    }]
    config_store.save_app_config(config)
    product, draft = seeded()
    product["sku_items"][0]["name"] = "红色款"
    product["sku_items"][1]["name"] = "规格 1" if ambiguous_missing_sku else "粉色款"
    raw = ai_model_probe_service._image_edit_probe_bytes()
    for item in product["source"]["image_pool"]:
        source = app_dir / f"reference-{item['id']}.png"
        source.write_bytes(raw)
        item["path"] = str(source)
    product = get_context().products.save_product(product)
    draft = get_context().products.draft_record(draft["draft_id"])
    return product, draft, raw


def plan():
    return ImageSetPlan.model_validate({"style": "简洁明亮，统一留白和字体", "pages": [{**page, "scope": "common", "sku_ids": []} for page in [
        {"key": "main", "title": "商品主图", "role": "main", "prompt": "根据全部参考素材重新设计主图", "source_image_ids": ["common", "red"]},
        {"key": "detail", "title": "材质细节", "role": "detail", "prompt": "展示已有材质纹理，不增加新结构", "source_image_ids": ["common"]},
        {"key": "scene", "title": "使用场景", "role": "scene", "prompt": "保留真实商品比例，设计使用环境", "source_image_ids": ["red"]},
    ]]}).model_dump()


def body(product, draft, request_id="set-first", **extra):
    return {"product_id": product["product_id"], "draft_id": draft["draft_id"],
            "updated_at": draft["updated_at"], "request_id": request_id, "plan": plan(), **extra}


def image_model(monkeypatch, raw, fail_scene=False):
    real_edit = getattr(image_translate_service.edit_images, "original", image_translate_service.edit_images)
    calls = []

    def fake(app, product, config, **kwargs):
        calls.append(kwargs)
        if fail_scene and "本页用途：scene" in kwargs["prompt"]:
            raise RuntimeError("服务繁忙")
        return real_edit(app, product, config, provider=lambda *_: [{"bytes": raw}], **kwargs)

    fake.original = real_edit
    monkeypatch.setattr(image_translate_service, "edit_images", fake)
    return calls


def test_preset_direct_builds_redraw_and_slot_plans_without_any_planner_model(app_dir):
    product, draft, _ = setup_sources(app_dir)
    sources = image_translate_service.select_source_images(product, ["common", "red"])

    # 1. 原图 1 对 1 换风直出，零规划模型依赖。
    redraw = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=sources, preset_id="clean_white_ecom",
        common_strategy="redraw_each", prompt="主图去文字，暖色调",
    )
    assert redraw.mode == "preset_direct"
    assert redraw.preset_id == "clean_white_ecom"
    assert redraw.user_prompt == "主图去文字，暖色调"
    assert len(redraw.pages) == 2
    assert redraw.pages[0].role == "main" and redraw.pages[0].source_image_ids == ["common"]
    assert redraw.pages[1].role != "main" and redraw.pages[1].source_image_ids == ["red"]

    # 2. 按预设固定槽位直出，每页聚焦 1~3 张参考图。
    slotted = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=sources, preset_id="yandex_vertical_info",
        common_strategy="preset_slots", count=4,
    )
    assert len(slotted.pages) == 4
    assert slotted.aspect_ratio == "3:4"
    assert slotted.pages[0].role == "main" and slotted.pages[0].source_image_ids == ["common"]
    assert all(1 <= len(page.source_image_ids) <= 3 for page in slotted.pages)


def test_missing_sku_inspection_deduplicates_sizes_and_enforces_ambiguous_guardrail(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir, ambiguous_missing_sku=True)
    # 新增 3 个仅服装尺码不同的黑色缺图 SKU：应合并为 1 组 missing_with_facts。
    for size in ("S", "M", "L"):
        sid = f"black-{size.lower()}"
        product["sku_items"].append({
            "id": sid, "name": f"黑色 / {size}", "options": {"颜色": "黑色", "尺码": size},
            "cost_cny": "20", "active": True, "image_asset_id": "",
        })
        draft["sku_items"].append({
            "sku_id": sid, "selected": True, "sku": f"SELL-{sid}", "stock": "10", "overrides": {},
        })
    product = get_context().products.save_product(product)
    get_context().products.save_draft_content(draft)
    draft = get_context().products.draft_record(draft["draft_id"])

    inspection = image_set_service.inspect_draft_sku_images(app_dir, product, draft)
    assert inspection["bound_sku_count"] == 1
    assert len(inspection["missing_with_facts"]) == 1
    assert inspection["missing_with_facts"][0]["sku_ids"] == ["black-s", "black-m", "black-l"]
    assert len(inspection["missing_needs_visual_fact"]) == 1
    assert inspection["missing_needs_visual_fact"][0]["sku_ids"] == ["fact-1"]

    # 外观模糊的缺图 SKU（fact-1 = 规格 1）在未提供 sku_visual_specs 时严格拒绝盲画。
    with pytest.raises(ValueError, match="不足以确认外观"):
        image_set_service.build_preset_image_set(
            app_dir=app_dir, config={}, product=product, draft=draft,
            sources=[], sku_ids=["fact-1"],
        )

    # 规格事实明确的缺图 SKU（黑色 S/M/L）自动合并为 1 张合成页；模糊 SKU 补齐描述后也可合成。
    built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=[], sku_ids=["black-s", "black-m", "black-l"],
        sku_visual_specs=[SkuVisualSpec(
            sku_ids=["fact-1"],
            reference_image_ids=["common"],
            visual_description="银色不锈钢主体，配 2 个硅胶密封圈。",
        )],
    )
    assert len(built.pages) == 2
    assert all(p.scope == "sku" and p.sku_source_mode == "synthesized" for p in built.pages)
    calls = image_model(monkeypatch, raw)
    result = image_set_service.generate_page(app_dir=app_dir, config={}, product=product, draft=draft, plan=built, page=built.pages[0])
    assert result["imagePoolItems"][0]["raw"]["image_set"]["synthesized_sku"] is True
    assert "银色不锈钢主体" in calls[0]["prompt"]


def test_custom_plan_mode_validates_references_and_combines_sku_pages(app_dir):
    product, draft, _ = setup_sources(app_dir)
    custom = image_set_service.build_custom_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        custom_pages=[
            CustomImageSetPageSpec(title="极简主图", role="main", prompt="纯白正面主图", source_image_ids=["common"]),
            CustomImageSetPageSpec(title="材质细节", role="detail", prompt="特写不锈钢拉丝纹理", source_image_ids=["common", "red"]),
        ],
        sku_ids=["fact-0", "fact-1"],
        style="统一浅灰极简棚拍风",
        prompt="去掉所有水印文字",
    )
    assert custom.mode == "custom_plan"
    assert len(custom.pages) == 4  # 2 common + 1 bound SKU + 1 synthesized missing SKU (粉色款)
    assert custom.pages[2].sku_source_mode == "original"
    assert custom.pages[3].sku_source_mode == "synthesized"

    with pytest.raises(ValueError, match="当前商品图片池"):
        image_set_service.build_custom_image_set(
            app_dir=app_dir, config={}, product=product, draft=draft,
            custom_pages=[CustomImageSetPageSpec(title="主图", role="main", prompt="主图", source_image_ids=["foreign"])],
        )


def test_generation_partial_success_preview_recovery_and_single_retry(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    original_skus = deepcopy(draft["sku_items"])
    calls = image_model(monkeypatch, raw, fail_scene=True)
    started, status = image_facade.generate_draft_image_set_payload(body(product, draft))
    assert status == 200 and started["image_batch"]["image_set"] == plan()
    done = finish(draft["draft_id"])
    assert (done["image_batch"]["success"], done["image_batch"]["failed"]) == (2, 1)
    assert done["draft"]["images"] == draft["images"]
    assert done["draft"]["sku_items"] == original_skus
    assert calls[0]["combine_references"]
    assert any(call["image_ids"] == ["common", "red"] for call in calls)
    restored, _ = image_facade.draft_image_state_payload({"draft_id": draft["draft_id"]})
    assert restored["image_batch"]["image_set"] == plan()
    assert restored["skuInspection"]["bound_sku_count"] == 1
    retained = {item["source_id"]: item["result_asset_ids"] for item in done["image_batch"]["items"] if item["status"] == "success"}
    for ids in retained.values():
        assert len(ids) == 1
        asset = next(item for item in done["product"]["source"]["image_pool"] if item["id"] == ids[0])
        assert not asset.get("derived_from_id")
        assert len(asset["raw"]["image_set"]["source_image_ids"]) >= 1
        expected_bytes, _ = image_media_service.normalize_image_bytes_for_storage(raw, ".png")
        assert (app_dir / asset["path"]).read_bytes() == expected_bytes
    retry_calls = image_model(monkeypatch, raw)
    retry = body(product, done["draft"], "set-retry", base_request_id="set-first", retry_page_ids=["scene"])
    image_facade.generate_draft_image_set_payload(retry)
    done_retry = finish(draft["draft_id"])
    assert done_retry["image_batch"]["success"] == 3
    assert all(item["result_asset_ids"] == retained[item["source_id"]] for item in done_retry["image_batch"]["items"] if item["source_id"] in retained)
    assert done_retry["draft"]["images"] == draft["images"]
    assert len(retry_calls) == 1 and "本页用途：scene" in retry_calls[0]["prompt"]


def test_adopted_set_can_regenerate_one_page_without_touching_sku_refs(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    image_model(monkeypatch, raw)
    image_facade.generate_draft_image_set_payload(body(product, draft))
    done = finish(draft["draft_id"])
    updated = deepcopy(done["draft"])
    updated["images"] = [{"asset_id": item["result_asset_ids"][0], "role": "main" if index == 0 else "detail", "order": index}
                         for index, item in enumerate(done["image_batch"]["items"])]
    get_context().products.save_draft_content(updated)
    adopted = get_context().products.draft_record(draft["draft_id"])
    calls = image_model(monkeypatch, raw)
    image_facade.generate_draft_image_set_payload(body(product, adopted, "after-adoption", base_request_id="set-first", retry_page_ids=["main"]))
    retried = finish(draft["draft_id"])
    assert len(calls) == 1
    assert retried["draft"]["images"] == adopted["images"]
    assert retried["draft"]["sku_items"] == adopted["sku_items"]


def test_duplicate_request_is_read_only_and_busy_draft_is_protected(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    entered, release = Event(), Event()
    calls = []
    real_generate = image_set_service.generate_page
    image_model(monkeypatch, raw)

    def generate(**kwargs):
        calls.append(kwargs["page"].key)
        entered.set()
        assert release.wait(10)
        return real_generate(**kwargs)

    monkeypatch.setattr(image_set_service, "generate_page", generate)
    request = body(product, draft)
    try:
        image_facade.generate_draft_image_set_payload(request)
        assert entered.wait(5)
        image_facade.generate_draft_image_set_payload(request)
        with pytest.raises(RequestValidationError, match="正在处理"):
            image_facade.generate_draft_image_set_payload(body(product, draft, "other"))
        with pytest.raises(RequestValidationError, match="其他操作"):
            image_facade.generate_draft_image_set_payload({**request, "plan": {**plan(), "style": "另一套"}})
        changed = deepcopy(draft); changed["images"] = []
        with pytest.raises(RequestValidationError, match="正在处理"):
            get_context().products.save_draft_content(changed)
    finally:
        release.set()
    done = finish(draft["draft_id"])
    assert done["image_batch"]["success"] == 3
    assert sorted(calls) == ["detail", "main", "scene"]


def test_invalid_plan_reference_and_stale_draft_do_not_start_models(monkeypatch, app_dir):
    product, draft, _ = setup_sources(app_dir)
    calls = []
    monkeypatch.setattr(image_set_service, "generate_page", lambda **kw: calls.append(kw))
    with pytest.raises(RequestValidationError, match="已更新"):
        image_facade.generate_draft_image_set_payload(body(product, draft, updated_at="old"))
    invalid = plan(); invalid["pages"][0]["source_image_ids"] = ["foreign"]
    with pytest.raises(RequestValidationError, match="不是当前"):
        image_facade.generate_draft_image_set_payload(body(product, draft, plan=invalid))
    invalid = plan(); invalid["pages"][1]["key"] = "main"
    with pytest.raises(RequestValidationError, match="方案无效"):
        image_facade.generate_draft_image_set_payload(body(product, draft, plan=invalid))
    assert calls == [] and get_context().image_batches.latest_for_draft(draft["draft_id"]) is None


def test_combined_references_use_one_native_image_request(monkeypatch, app_dir):
    _, _, raw = setup_sources(app_dir)
    calls = []

    class Images:
        async def edit(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(raw).decode(), url=None)])

    class FakeProvider(Provider):
        @property
        def name(self): return "test"
        @property
        def base_url(self): return "https://example.com/v1"
        @property
        def client(self): return SimpleNamespace(images=Images())

    monkeypatch.setattr(ai_direct_request_service, "create_pydantic_model_binding", lambda *_a, **_k: replace(
        _binding(required=("image_edit",)), model=OpenAIImagesModel("test-image", provider=FakeProvider())))
    kwargs = dict(app_dir=app_dir, use_case_id="image.translate", model={}, required_capabilities=("image_edit",),
                  prompt="重新构图", mode="image_set", size="1024x1024", quality="medium", count=1,
                  timeout_seconds=30, combine_references=True)
    result = ai_direct_request_service.edit_images(**kwargs, images=[{"id": "a", "path": "reference-common.png"}, {"id": "b", "path": "reference-red.png"}])
    assert len(result) == 1 and len(calls) == 1 and len(calls[0]["image"]) == 2
    with pytest.raises(ValueError, match="无法读取"):
        ai_direct_request_service.edit_images(**kwargs, images=[{"id": "a", "path": "reference-common.png"}, {"id": "b", "path": "missing.png"}])
    assert len(calls) == 1


def test_request_contract_validates_count_and_retry_shape():
    with pytest.raises(RequestValidationError):
        validate_request_payload({"product_id": "p", "draft_id": "d", "updated_at": "v", "source_image_ids": ["a"], "count": 20}, endpoint="/api/draft-images/plan-set")
    with pytest.raises(RequestValidationError):
        validate_request_payload({"product_id": "p", "draft_id": "d", "updated_at": "v", "request_id": "r", "retry_page_ids": "page"}, endpoint="/api/draft-images/generate-set")


def test_sku_only_plans_and_generates_exactly_one_sku_without_any_vision_model(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    sku_id = draft["sku_items"][0]["sku_id"]
    request = {"product_id": product["product_id"], "draft_id": draft["draft_id"], "updated_at": draft["updated_at"],
               "source_image_ids": [], "sku_ids": [sku_id], "prompt": "使用浅蓝色背景"}
    endpoint = "/api/draft-images/plan-set"
    with pytest.raises(RequestValidationError):
        validate_request_payload({**request, "sku_ids": []}, endpoint=endpoint)
    result, status = image_facade.plan_draft_image_set_payload(validate_request_payload(request, endpoint=endpoint))
    assert status == 200
    [page] = result["plan"]["pages"]
    assert page["scope"] == "sku" and page["sku_ids"] == [sku_id] and page["source_image_ids"] == ["red"]
    calls = image_model(monkeypatch, raw)
    image_facade.generate_draft_image_set_payload(body(product, draft, plan=result["plan"]))
    done = finish(draft["draft_id"])
    assert done["image_batch"]["success"] == 1 and len(calls) == 1
    assert calls[0]["image_ids"] == ["red"] and request["prompt"] in calls[0]["prompt"]
    assert done["draft"]["images"] == draft["images"]


def test_sku_plan_deduplicates_shared_source_and_generates_separate_assets(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    product["sku_items"][1]["image_asset_id"] = "red"
    product = get_context().products.save_product(product)
    draft = get_context().products.draft_record(draft["draft_id"])
    ids = [row["sku_id"] for row in draft["sku_items"]]
    planned, status = image_facade.plan_draft_image_set_payload({
        **body(product, draft), "source_image_ids": ["common"], "sku_ids": ids,
        "common_strategy": "preset_slots", "count": 3,
    })
    assert status == 200
    spec = planned["plan"]
    assert spec["common_strategy"] == "preset_slots"
    assert len(spec["pages"]) == 4
    sku_page = spec["pages"][-1]
    assert sku_page["scope"] == "sku" and sku_page["sku_ids"] == ids and sku_page["source_image_ids"] == ["red"]
    calls = image_model(monkeypatch, raw)
    image_facade.generate_draft_image_set_payload(body(product, draft, plan=spec))
    done = finish(draft["draft_id"])
    assert done["image_batch"]["success"] == 4 and len(calls) == 4
    assert done["draft"]["images"] == draft["images"]
    assert done["draft"]["sku_items"] == draft["sku_items"]
    sku_result = next(item for item in done["image_batch"]["items"] if item["source_id"] == sku_page["key"])
    asset_id = sku_result["result_asset_ids"][0]
    asset = next(item for item in done["product"]["source"]["image_pool"] if item["id"] == asset_id)
    assert asset["is_sku"] and asset["raw"]["image_set"]["sku_ids"] == ids
    sku_call = next(call for call in calls if call["image_ids"] == ["red"])
    assert "纯实物无文字主图" in sku_call["prompt"]
    adopted = deepcopy(done["draft"])
    adopted["images"] = [{"asset_id": item["result_asset_ids"][0], "role": "main" if index == 0 else "detail", "order": index}
                         for index, item in enumerate(done["image_batch"]["items"][:-1])]
    for row in adopted["sku_items"]:
        row.setdefault("overrides", {})["image_asset_id"] = asset_id
    _, error, status = get_context().products.save_draft_content(adopted)
    assert status == 200 and error is None
    saved = get_context().products.draft_record(draft["draft_id"])
    assert asset_id not in {ref["asset_id"] for ref in saved["images"]}
    assert all(row["overrides"]["image_asset_id"] == asset_id for row in saved["sku_items"])
    retry_calls = image_model(monkeypatch, raw)
    image_facade.generate_draft_image_set_payload(body(product, saved, "sku-retry", base_request_id="set-first", retry_page_ids=[sku_page["key"]]))
    retried = finish(draft["draft_id"])
    assert len(retry_calls) == 1 and retry_calls[0]["image_ids"] == ["red"]
    assert retried["draft"]["sku_items"] == saved["sku_items"]
    assert retried["image_batch"]["success"] == 4


def test_sku_target_scope_cannot_be_guessed_or_expanded(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    sku_id = draft["sku_items"][0]["sku_id"]
    targets = image_set_service.sku_image_targets(product, draft, [sku_id])
    spec = image_set_service.assemble_image_set(ImageSetPlan.model_validate(plan()), targets).model_dump()
    spec["pages"][-1]["source_image_ids"] = ["common"]
    with pytest.raises(RequestValidationError, match="关联已变化"):
        image_facade.generate_draft_image_set_payload(body(product, draft, plan=spec))
    with pytest.raises(ValueError, match="未启用"):
        image_set_service.sku_image_targets(product, draft, ["foreign"])
    unselected = deepcopy(draft); unselected["sku_items"][0]["selected"] = False
    with pytest.raises(ValueError, match="未启用"):
        image_set_service.sku_image_targets(product, unselected, [sku_id])
    missing = deepcopy(draft); missing["sku_items"][0].setdefault("overrides", {})["image_asset_id"] = ""
    with pytest.raises(ValueError, match="缺少独立图片"):
        image_set_service.sku_image_targets(product, missing, [sku_id])
    assert get_context().image_batches.latest_for_draft(draft["draft_id"]) is None
    calls = image_model(monkeypatch, raw)
    scoped = image_set_service.assemble_image_set(ImageSetPlan.model_validate(plan()), targets)
    image_set_service.generate_page(app_dir=app_dir, config={}, product=product, draft=draft, plan=scoped, page=scoped.pages[-1])
    assert calls[0]["image_ids"] == ["red"]
    assert product["sku_items"][1]["name"] not in calls[0]["prompt"]
    assert "商品视觉事实" not in calls[0]["prompt"]


def test_older_common_plan_still_loads_and_sku_pages_do_not_consume_common_count():
    old = {"style": "简洁明亮，统一留白和字体", "pages": [
        {"key": "main", "title": "商品主图", "role": "main", "prompt": "主图", "source_image_ids": ["common"]},
        {"key": "detail", "title": "材质细节", "role": "detail", "prompt": "细节", "source_image_ids": ["common"]},
    ]}
    parsed = ImageSetPlan.model_validate(old)
    assert parsed.common_strategy is None
    assert all(page.scope == "common" and not page.sku_ids for page in parsed.pages)
    combined = image_set_service.assemble_image_set(parsed, [
        {"source_id": f"image-{i}", "sku_ids": [f"sku-{i}"]} | {"names": [f"规格 {i}"]} for i in range(13)
    ])
    assert len(combined.pages) == 15


def test_missing_sku_parenthetical_shoe_size_deduplicates_while_keeping_visual_variant(app_dir):
    product, draft, _ = setup_sources(app_dir)
    product["sku_items"] = [
        {"id": f"sandal_{sz}", "name": f"黄色 / {sz}（儿童款）", "options": {"颜色": "黄色", "尺码": f"{sz}（儿童款）"}, "image_asset_id": "", "active": True}
        for sz in range(26, 36)
    ] + [
        {"id": "sandal_fur", "name": "黄色 / 36（加绒款）", "options": {"颜色": "黄色", "尺码": "36（加绒款）"}, "image_asset_id": "", "active": True}
    ]
    draft["sku_items"] = [
        {"sku_id": row["id"], "sku": row["id"], "selected": True, "overrides": {}}
        for row in product["sku_items"]
    ]
    inspection = image_set_service.inspect_draft_sku_images(app_dir, product, draft)
    assert inspection["missing_needs_visual_fact"] == []
    # 26..35（儿童款）合并为 1 组，36（加绒款）因含视觉词“加绒”保留为独立组。
    groups = inspection["missing_with_facts"]
    assert len(groups) == 2
    sizes = sorted(len(g["sku_ids"]) for g in groups)
    assert sizes == [1, 10]


def test_bound_sku_targets_deduplicate_identical_content_sha256(app_dir):
    product, draft, _ = setup_sources(app_dir)
    pool = product["source"]["image_pool"]
    red_copy = {**next(item for item in pool if item["id"] == "red"), "id": "red_dup", "content_sha256": "deadbeef" * 8}
    next(item for item in pool if item["id"] == "red")["content_sha256"] = "deadbeef" * 8
    pool.append(red_copy)
    product["sku_items"][1]["image_asset_id"] = "red_dup"
    draft["sku_items"][1]["overrides"] = {}
    targets = image_set_service.sku_image_targets(product, draft, [row["sku_id"] for row in draft["sku_items"]])
    assert len(targets) == 1
    assert set(targets[0]["sku_ids"]) == {row["sku_id"] for row in draft["sku_items"]}


def test_bound_sku_targets_fallback_to_file_sha256_when_pool_hash_missing(app_dir):
    product, draft, raw = setup_sources(app_dir)
    pool = product["source"]["image_pool"]
    red_item = next(item for item in pool if item["id"] == "red")
    red_item["content_sha256"] = ""
    dup_path = app_dir / "reference-red-copy.png"
    dup_path.write_bytes(raw)
    pool.append({**red_item, "id": "red_copy", "path": str(dup_path), "content_sha256": ""})
    product["sku_items"][1]["image_asset_id"] = "red_copy"
    draft["sku_items"][1]["overrides"] = {}

    sku_ids = [row["sku_id"] for row in draft["sku_items"]]
    targets = image_set_service.sku_image_targets(product, draft, sku_ids, app_dir=app_dir)
    assert len(targets) == 1
    assert set(targets[0]["sku_ids"]) == set(sku_ids)

    built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=[], sku_ids=sku_ids, preset_id="yandex_vertical_info",
    )
    assert len(built.pages) == 1
    image_set_service.validate_sku_pages(built, product, draft, app_dir=app_dir)


def test_common_page_prompt_omits_sku_variants_and_uses_human_language_name(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    product["sku_items"][0]["name"] = "ZSY01-单千斤顶"
    product["sku_items"][1]["name"] = "ZSY01-千斤顶+扳手套装+无线遥控"
    product["source"]["attributes"] = {
        "品牌": "ZS",
        "类型": "电动千斤顶",
        "型号": "ZSY01-B02 数显千斤顶+扳手套装+无线遥控",
        "主要下游平台": "LAZADA",
        "minOrderQuantity": "1",
    }
    draft["attributes"] = {"14805583": {"unit": "шт", "value": "1"}}
    draft["platform"] = "yandex"
    draft["language"] = "ru-RU"
    built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=image_translate_service.select_source_images(product, ["common", "red"]),
        preset_id="yandex_vertical_info", common_strategy="redraw_each",
    )
    calls = image_model(monkeypatch, raw)
    # 副图（非 no_text_page）保留精简商品视觉事实，隔离无关 ERP 属性与其他 SKU 配件。
    image_set_service.generate_page(
        app_dir=app_dir, config={}, product=product, draft=draft, plan=built, page=built.pages[1],
    )
    secondary_prompt = calls[0]["prompt"]
    assert "扳手套装" not in secondary_prompt
    assert "无线遥控" not in secondary_prompt
    assert "LAZADA" not in secondary_prompt
    assert "14805583" not in secondary_prompt
    assert '"品牌": "ZS"' in secondary_prompt
    assert '"目标语言": "俄语"' in secondary_prompt
    assert '"目标语言": "ru-RU"' not in secondary_prompt

    # 首图启用 no_text_page：极简直达，剔除冗余中文属性 JSON、副图卡片风格与“图片上图目标语言”，锁定纯白底。
    image_set_service.generate_page(
        app_dir=app_dir, config={}, product=product, draft=draft, plan=built, page=built.pages[0],
    )
    prompt = calls[1]["prompt"]
    assert "图片上图目标语言" not in prompt
    assert "副图采用" not in prompt
    assert "商品视觉事实" not in prompt
    assert "纯实物无文字主图" in prompt
    assert "#FFFFFF" in prompt
    assert "严禁旋转或倒立" in prompt

    # 已绑图 SKU 页同样走极简无文字纯白底直达路径，不再注入冗余中文规格 JSON。
    sku_built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=[], sku_ids=[draft["sku_items"][0]["sku_id"]],
        preset_id="yandex_vertical_info", common_strategy="redraw_each",
    )
    image_set_service.generate_page(
        app_dir=app_dir, config={}, product=product, draft=draft, plan=sku_built, page=sku_built.pages[0],
    )
    sku_prompt = calls[2]["prompt"]
    assert "图片上图目标语言" not in sku_prompt
    assert "副图采用" not in sku_prompt
    assert "商品视觉事实" not in sku_prompt
    assert "纯实物无文字主图" in sku_prompt
    assert "#FFFFFF" in sku_prompt
    assert len(sku_prompt) < 420


def test_generate_page_forwards_aspect_ratio_and_persists_unified_image_trace(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    product["sku_items"][0]["name"] = "ZSY01-单千斤顶"
    product["sku_items"][0]["options"] = "ZSY01-单千斤顶"
    draft["platform"] = "yandex"
    draft["language"] = "ru-RU"

    built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=[], sku_ids=[draft["sku_items"][0]["sku_id"]],
        preset_id="clean_white_ecom", common_strategy="redraw_each",
    )
    assert built.aspect_ratio == "1:1"
    with monkeypatch.context() as scoped:
        calls = image_model(scoped, raw)
        image_set_service.generate_page(
            app_dir=app_dir, config={}, product=product, draft=draft, plan=built, page=built.pages[0],
        )
    assert calls[0]["aspect_ratio"] == "1:1"
    assert '"id":' not in calls[0]["prompt"]
    assert '"选项":' not in calls[0]["prompt"]
    assert len(calls[0]["prompt"]) < 750

    # 验证固定槽位参考图上限为 2 张，且商品无数字尺寸时 size 槽位不要求画尺寸标尺线。
    slots_built = image_set_service.build_preset_image_set(
        app_dir=app_dir, config={}, product=product, draft=draft,
        sources=image_translate_service.select_source_images(product, ["common", "red"]),
        sku_ids=[], preset_id="yandex_vertical_info", common_strategy="preset_slots",
    )
    assert all(len(page.source_image_ids) <= 2 for page in slots_built.pages)
    size_page = next(page for page in slots_built.pages if page.role == "size")
    assert size_page.title == "核心结构与收纳"
    assert "不画空白尺寸标尺箭头" in size_page.prompt
    assert "互不重复" in size_page.prompt

    # 验证单原图编辑自动落盘统一 trace 与 source_diff_mad / suspected_unchanged。
    unchanged_res = image_translate_service.edit_images(
        app_dir,
        product,
        app_config={},
        prompt="去除中文海报文字并居中主体",
        platform="yandex",
        image_ids=["red"],
        combine_references=True,
        aspect_ratio="1:1",
        provider=lambda cfg, req: [{
            "provider": "Gemini Canvas",
            "mode": "edit",
            "source_id": "red",
            "bytes": raw,
            "suffix": ".png",
            "trace": {
                "channel": "gemini_canvas",
                "requested_model": "gemini-3.1-flash-image-preview",
                "actual_model_version": "gemini-3.1-flash-image",
                "thought_summary": "Keep main item and remove Chinese banner.",
                "thought_image_count": 1,
                "has_thought_signature": True,
                "usage": {"prompt_tokens": 500, "output_tokens": 1100, "total_tokens": 1600, "invocation_rounds": 1},
            },
        }],
    )
    assert unchanged_res["ok"]
    unchanged_trace = unchanged_res["imagePoolItems"][0]["raw"]["image_edit"]["trace"]
    assert unchanged_trace["channel"] == "gemini_canvas"
    assert unchanged_trace["actual_model_version"] == "gemini-3.1-flash-image"
    assert unchanged_trace["request_params"]["aspect_ratio"] == "1:1"
    assert unchanged_trace["source_diff_mad"] == 0.0
    assert unchanged_trace["suspected_unchanged"] is True

    from io import BytesIO
    from PIL import Image
    different_buf = BytesIO()
    Image.new("RGB", (64, 64), (10, 220, 240)).save(different_buf, "PNG")
    changed_res = image_translate_service.edit_images(
        app_dir,
        product,
        app_config={},
        prompt="去除中文海报文字并居中主体",
        platform="yandex",
        image_ids=["red"],
        combine_references=True,
        aspect_ratio="1:1",
        provider=lambda cfg, req: [{
            "provider": "Gemini Canvas",
            "mode": "edit",
            "source_id": "red",
            "bytes": different_buf.getvalue(),
            "suffix": ".png",
        }],
    )
    assert changed_res["ok"]
    changed_trace = changed_res["imagePoolItems"][0]["raw"]["image_edit"]["trace"]
    assert changed_trace["source_diff_mad"] > 8.0
    assert changed_trace["suspected_unchanged"] is False


def test_canvas_square_no_text_page_reframes_via_vertical_3_4_without_affecting_scenes(monkeypatch, app_dir):
    from io import BytesIO
    from PIL import Image
    from erp_web.services import ai_model_config

    product, draft, _ = setup_sources(app_dir)
    # 源图设为 1:1 近似方图，模型设为 Gemini Canvas。
    sq_buf = BytesIO()
    Image.new("RGB", (80, 80), (255, 255, 255)).save(sq_buf, format="PNG")
    for item in product["source"]["image_pool"]:
        (app_dir / f"reference-{item['id']}.png").write_bytes(sq_buf.getvalue())
    portrait_buf = BytesIO()
    portrait_img = Image.new("RGB", (60, 80), (254, 254, 255))
    for y in range(20, 60):
        for x in range(15, 45):
            portrait_img.putpixel((x, y), (245, 95, 20))
    portrait_img.save(portrait_buf, format="PNG")
    portrait_bytes = portrait_buf.getvalue()

    canvas_cfg = {
        "ai_models": [ai_model_config.fixed_canvas_model({"model": "gemini-3.1-flash-image-preview"})],
        "ai_use_case_bindings": {"image.translate": {"model_id": "gemini_canvas_browser"}},
    }
    plan_1x1 = image_set_service.build_preset_image_set(
        app_dir=app_dir,
        config=canvas_cfg,
        product=product,
        draft=draft,
        sources=image_translate_service.select_source_images(product, ["common", "red"]),
        sku_ids=[draft["sku_items"][0]["sku_id"]],
        preset_id="clean_white_ecom",
        common_strategy="preset_slots",
    )
    assert plan_1x1.aspect_ratio == "1:1"
    sku_page = next(p for p in plan_1x1.pages if p.scope == "sku")
    scene_page = next(p for p in plan_1x1.pages if p.role == "scene")

    with monkeypatch.context() as scoped:
        calls = image_model(scoped, portrait_bytes)
        sku_result = image_set_service.generate_page(
            app_dir=app_dir, config=canvas_cfg, product=product, draft=draft, plan=plan_1x1, page=sku_page,
        )
        scene_result = image_set_service.generate_page(
            app_dir=app_dir, config=canvas_cfg, product=product, draft=draft, plan=plan_1x1, page=scene_page,
        )

    # 1. Canvas 下单图 1:1 纯实物 SKU 页自动走 3:4 出图 + 无缝扩方，落盘仍为严格 1:1 且 trace 留痕。
    assert calls[0]["aspect_ratio"] == "3:4"
    assert calls[0].get("reframe_to_square") is True
    assert "3:4 竖版" in calls[0]["prompt"]
    sku_item = sku_result["imagePoolItems"][0]
    assert sku_item["width"] == 80 and sku_item["height"] == 80
    assert sku_item["raw"]["image_edit"]["trace"]["request_params"]["reframed_to_square"] is True

    # 2. 场景副图（非 no_text_page）不受破锁逻辑影响，保持原生 1:1 且不扩边。
    assert calls[1]["aspect_ratio"] == "1:1"
    assert not calls[1].get("reframe_to_square")
    scene_item = scene_result["imagePoolItems"][0]
    assert scene_item["width"] == 60 and scene_item["height"] == 80

    # 3. 含用户自定义提示词时同样保持原生 1:1，不强行覆盖。
    custom_plan = plan_1x1.model_copy(update={"user_prompt": "放在深色木桌上拍摄"})
    with monkeypatch.context() as scoped:
        calls_custom = image_model(scoped, portrait_bytes)
        image_set_service.generate_page(
            app_dir=app_dir, config=canvas_cfg, product=product, draft=draft, plan=custom_plan, page=sku_page,
        )
    assert calls_custom[0]["aspect_ratio"] == "1:1"
    assert not calls_custom[0].get("reframe_to_square")


def test_failed_image_batch_item_persists_failure_trace(monkeypatch, app_dir):
    from erp_web.services.desktop_connection_service import DesktopUnavailable

    product, draft, raw = setup_sources(app_dir)
    planned, status = image_facade.plan_draft_image_set_payload({
        **body(product, draft),
        "source_image_ids": ["common"],
        "sku_ids": [],
        "common_strategy": "redraw_each",
        "count": 1,
    })
    assert status == 200
    spec = planned["plan"]

    def fail_with_trace(*args, **kwargs):
        exc = DesktopUnavailable("Canvas 思考轮次耗尽输出上限，未返回图片（MAX_TOKENS）")
        exc.trace = {
            "channel": "gemini_canvas",
            "finish_reason": "MAX_TOKENS",
            "attempts": 2,
            "retried_reasons": ["empty_image_max_tokens"],
            "usage": {"prompt_tokens": 441, "thought_tokens": 2564, "output_tokens": 1694, "invocation_rounds": 4},
        }
        raise exc

    monkeypatch.setattr(image_translate_service, "edit_images", fail_with_trace)
    image_facade.generate_draft_image_set_payload(body(product, draft, plan=spec))
    done = finish(draft["draft_id"])
    failed_item = done["image_batch"]["items"][0]
    assert failed_item["status"] == "failed"
    assert failed_item["trace"]["finish_reason"] == "MAX_TOKENS"
    assert failed_item["trace"]["attempts"] == 2
    assert failed_item["trace"]["usage"]["invocation_rounds"] == 4
