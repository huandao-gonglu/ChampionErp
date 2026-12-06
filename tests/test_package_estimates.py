"""包装估算覆盖原生人工确认、失效控制、读图护栏、容积自检和区间试算。"""
import asyncio
from copy import deepcopy
import io
import json

from PIL import Image
import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, TextPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from erp_web.facades.agent_capability_facade import (
    _read_product_images_in_conversation,
    build_global_chat_toolset,
)
from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
from erp_web.runtime_units.package_estimate_capabilities import (
    CONFIRM,
    PROPOSE,
    _size_check,
    draft_package_estimates_preview,
    draft_package_estimates_propose,
    PackageEstimateScope,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.image_capabilities import ProductImageReadRequest
from erp_web.schemas.package_estimates import (
    EdgeEstimate,
    PackageEstimatesProposeRequest,
    PackageEstimatesRequest,
    PackageFreightPreviewRequest,
)
from erp_web.services import ai_direct_request_service
from erp_web.services.ai_model_factory import PydanticModelBinding
from erp_web.services.capability_errors import BusinessCapabilityError
from tests.ai_code_mode_helpers import discovering_tools, python_call
from tests.test_draft_edit_capabilities import seed_draft
from tests.test_native_agent_integration import CONVERSATION, body, service


@pytest.mark.parametrize("vision,complete", [(True, False), (False, False), (True, True)])
def test_draft_page_discloses_package_tools_before_search(tmp_path, vision, complete):
    app, draft_id = seed_draft()
    if complete:
        product, _ = proposal(app, draft_id)
        app.products.update_product_sku_facts({
            "product_id": product["product_id"], "expected_updated_at": product["updated_at"],
            "changes": [{"sku_id": sku["id"], "package_dimensions": {"length_cm": 10, "width_cm": 8, "height_cm": 5}}
                        for sku in product["sku_items"]],
        })
    seen = []

    async def model(messages, info):
        seen.append({tool.name for tool in info.function_tools})
        yield "已核对工具。"

    caps = ["chat", "tool_calling"] + (["image_understanding"] if vision else [])
    config = {"ai_models": [{"id": "test", "capabilities": caps}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app, chat_config=config))
    run = ui.prepare_run(body("准备这个草稿", page_context={"page": "draft_editor", "draft_id": draft_id}))
    asyncio.run(run.stream(lambda _: None))
    names, = seen
    assert (CONFIRM in names) == (not complete)
    assert ("draft_package_estimates_preview" in names) == (not complete)
    assert ("product_image_read" in names) == (vision and not complete)


@pytest.mark.parametrize("via_python", [False, True])
def test_pricing_missing_size_discloses_tools_without_page_or_target(tmp_path, via_python):
    app, draft_id = seed_draft()
    seen = []
    async def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        seen.append(names)
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_pricing_preview"]}', tool_call_id="find")}
        elif len(seen) == 2:
            call = python_call if via_python else DeltaToolCall
            yield {0: call(name="draft_pricing_preview", json_args=json.dumps({"draft_id": draft_id}), tool_call_id="price")}
        else:
            yield "已收到包装资料缺项。"
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(ui.prepare_run(body("核价")).stream(lambda _: None))
    assert len(seen) == 3 and all(CONFIRM not in names for names in seen[:2])
    assert {CONFIRM, "draft_package_estimates_preview", "product_read"} <= seen[2]


def test_package_tools_stay_visible_across_followup_user_reply_without_oscillating(tmp_path):
    """缺尺寸草稿激活包装工具后，后续用户回复新消息（如回答其他缺口）不得撤回包装工具导致缓存震荡。"""
    app, draft_id = seed_draft()
    seen: list[set[str]] = []

    async def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        seen.append(names)
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_pricing_preview"]}', tool_call_id="find")}
        elif len(seen) == 2:
            yield {0: DeltaToolCall(name="draft_pricing_preview", json_args=json.dumps({"draft_id": draft_id}), tool_call_id="price")}
        elif len(seen) == 3:
            yield "请先确认其他商品库存。"
        else:
            yield "已收到库存回复，继续处理包装估算。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(ui.prepare_run(body("核价", message_id="m1")).stream(lambda _: None))
    asyncio.run(ui.prepare_run(body("100", message_id="m2")).stream(lambda _: None))
    assert len(seen) == 4
    assert {CONFIRM, "draft_package_estimates_preview", "product_read"} <= seen[2]
    assert {CONFIRM, "draft_package_estimates_preview", "product_read"} <= seen[3]


def proposal(app, draft_id):
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    return product, {
        "draft_id": draft_id, "expected_product_updated_at": product["updated_at"], "estimates": [{
            "sku_id": "sku-0", "dimensions": {"length_cm": {"low": 30, "suggested": 32, "high": 35}},
            "basis": "该 SKU 图标注本体长 28 cm，预计两端合计预留 2–7 cm。",
        }],
    }


def create_proposal_id(app, draft_id, *, require_full_coverage=False):
    product, args = proposal(app, draft_id)
    result = draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({**args, "require_full_coverage": require_full_coverage}),
        PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals),
    )
    return product, args, result.proposal_id


@pytest.mark.parametrize("decision", ["approve", "deny", "stale"])
def test_ask_mode_waits_for_package_review(tmp_path, decision):
    app, draft_id = seed_draft()
    original, args, proposal_id = create_proposal_id(app, draft_id)
    confirm_args = {"proposal_id": proposal_id}
    read = lambda: app.db.load_product_model(original["product_id"])

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM for msg in messages for part in msg.parts):
            yield "已收到处理结果。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args=json.dumps(confirm_args), tool_call_id="estimate")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: "ask"
    asyncio.run(ui.prepare_run(body("估算包装", target_draft_ids=[draft_id])).stream(lambda _: None))
    assert read() == original
    dumped = ui.dump_ui_messages(CONVERSATION)
    part, = [p for m in dumped["messages"] for p in m["parts"] if p.get("state") == "approval-requested"]
    assert part["input"] == confirm_args
    pending_call, = dumped["pending_tool_calls"]
    assert pending_call["review"]["proposal_id"] == proposal_id
    assert pending_call["review"]["groups"][0]["sku_count"] == 1
    if decision == "stale":
        app.products.update_product_sku_facts({"product_id": original["product_id"], "expected_updated_at": original["updated_at"],
                                              "changes": [{"sku_id": "sku-0", "package_dimensions": {"length_cm": 37}}]})
    before = read()
    part["state"] = "approval-responded"
    part["approval"]["approved"] = decision != "deny"
    payload = {"id": CONVERSATION, "trigger": "submit-message",
               "messages": [{"id": "review", "role": "assistant", "parts": [part]}]}
    asyncio.run(ui.prepare_run(json.dumps(payload).encode(), approval_token="test-token").stream(lambda _: None))
    saved = read()
    if decision != "approve":
        assert saved == before
        return
    row = saved["sku_items"][0]
    assert row["package_dimensions"] == {**original["sku_items"][0]["package_dimensions"], "length_cm": "32.0"}
    assert row["package_estimates"]["length_cm"] == {**args["estimates"][0]["dimensions"]["length_cm"], "basis": args["estimates"][0]["basis"]}
    assert saved["sku_items"][1:] == original["sku_items"][1:]
    assert not app.products.draft_record(draft_id)["sku_items"][0]["pricing"]["applied"]
    # 旧版编辑器不知道估算标记；表单回传不能抹去或伪造服务端的来源。
    legacy = deepcopy(saved)
    legacy["sku_items"][0].pop("package_estimates")
    legacy["sku_items"][1]["package_estimates"] = deepcopy(row["package_estimates"])
    saved = app.products.save_product_profile(legacy)
    assert saved["sku_items"][0]["package_estimates"] == row["package_estimates"]
    assert "package_estimates" not in saved["sku_items"][1]
    app.products.update_product_sku_facts({"product_id": saved["product_id"], "expected_updated_at": saved["updated_at"],
                                          "changes": [{"sku_id": "sku-0", "package_dimensions": {"length_cm": 30}}]})
    assert "package_estimates" not in read()["sku_items"][0]


@pytest.mark.parametrize("mode", ["auto", "full"])
def test_auto_and_full_modes_auto_approve_package_estimates(tmp_path, mode):
    app, draft_id = seed_draft()
    original, args, proposal_id = create_proposal_id(app, draft_id)
    read = lambda: app.db.load_product_model(original["product_id"])

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM for msg in messages for part in msg.parts):
            yield "包装尺寸估算已自动保存。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args=json.dumps({"proposal_id": proposal_id}), tool_call_id="estimate")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: mode
    asyncio.run(ui.prepare_run(body("估算包装", target_draft_ids=[draft_id])).stream(lambda _: None))
    pending = [p for m in ui.dump_ui_messages(CONVERSATION)["messages"] for p in m["parts"] if p.get("state") == "approval-requested"]
    assert pending == []
    saved = read()
    row = saved["sku_items"][0]
    assert row["package_dimensions"] == {**original["sku_items"][0]["package_dimensions"], "length_cm": "32.0"}
    assert row["package_estimates"]["length_cm"] == {**args["estimates"][0]["dimensions"]["length_cm"], "basis": args["estimates"][0]["basis"]}
    assert not app.products.draft_record(draft_id)["sku_items"][0]["pricing"]["applied"]


def test_grouped_proposal_handles_130_skus_with_tiny_confirm_payload_and_coverage_check(tmp_path):
    """130 SKU 大草稿通过 groups 一次性提议并确认，不受 100 项限制，顶层确认参数 < 1KB，且强制覆盖校验。"""
    app, draft_id = seed_draft()
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    product["sku_items"] = [
        {
            "id": f"sku-{i}",
            "active": True,
            "name": f"{'50只装' if i < 50 else '100只盒装'} / 规格{i}",
            "options": {"规格": f"{'50只装' if i < 50 else '100只盒装'}-{i}"},
            "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.5"},
        }
        for i in range(130)
    ]
    draft_key = next(iter(product["drafts"]))
    product["drafts"][draft_key]["sku_items"] = [
        {"sku_id": f"sku-{i}", "selected": True, "pricing": {"applied": False}}
        for i in range(130)
    ]
    saved_product = app.products.save_product(product)
    scope = PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals)

    # 漏掉最后 10 个 SKU 必须报 PACKAGE_ESTIMATE_INCOMPLETE 并点名缺失 SKU。
    with pytest.raises(BusinessCapabilityError) as incomplete:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved_product["updated_at"],
                "groups": [{
                    "label": "不全分组",
                    "sku_ids": [f"sku-{i}" for i in range(120)],
                    "dimensions": {
                        "length_cm": {"low": 20, "suggested": 24, "high": 26},
                        "width_cm": {"low": 10, "suggested": 12, "high": 14},
                        "height_cm": {"low": 6, "suggested": 7, "high": 9},
                    },
                    "basis": "按包装规格推算",
                }],
            }),
            scope,
        )
    assert incomplete.value.code == "PACKAGE_ESTIMATE_INCOMPLETE"
    assert incomplete.value.details["missing_count"] == 10

    # 完整覆盖 130 个 SKU 分 2 组提议，并走自动审批确认落库。
    proposed = draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({
            "draft_id": draft_id,
            "expected_product_updated_at": saved_product["updated_at"],
            "groups": [
                {
                    "label": "50只装",
                    "sku_ids": [f"sku-{i}" for i in range(50)],
                    "dimensions": {
                        "length_cm": {"low": 22, "suggested": 24, "high": 26},
                        "width_cm": {"low": 11, "suggested": 12, "high": 14},
                        "height_cm": {"low": 6, "suggested": 7, "high": 8},
                    },
                    "basis": "50只袋装推算",
                },
                {
                    "label": "100只盒装",
                    "sku_ids": [f"sku-{i}" for i in range(50, 130)],
                    "dimensions": {
                        "length_cm": {"low": 24, "suggested": 26, "high": 28},
                        "width_cm": {"low": 13, "suggested": 14, "high": 16},
                        "height_cm": {"low": 8, "suggested": 9, "high": 10},
                    },
                    "basis": "100只盒装推算",
                },
            ],
        }),
        scope,
    )
    assert proposed.sku_count == 130
    assert proposed.group_count == 2
    confirm_json = json.dumps({"proposal_id": proposed.proposal_id})
    assert len(confirm_json) < 128

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM for msg in messages for part in msg.parts):
            yield "130 个规格已保存。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args=confirm_json, tool_call_id="confirm-130")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: "auto"
    asyncio.run(ui.prepare_run(body("批量确认包装", target_draft_ids=[draft_id])).stream(lambda _: None))
    reloaded = app.db.load_product_model(saved_product["product_id"])
    assert len(reloaded["sku_items"]) == 130
    assert reloaded["sku_items"][0]["package_dimensions"]["length_cm"] == "24.0"
    assert reloaded["sku_items"][129]["package_dimensions"]["length_cm"] == "26.0"
    assert reloaded["sku_items"][129]["package_estimates"]["length_cm"]["basis"] == "100只盒装推算"


def test_expired_proposal_id_is_rejected(tmp_path):
    app, draft_id = seed_draft()

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        returns = [part for msg in messages for part in msg.parts if isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM]
        if returns:
            assert returns[-1].content["error"]["code"] == "PACKAGE_ESTIMATE_PROPOSAL_EXPIRED"
            yield "提议已过期，需重新生成。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args='{"proposal_id":"pkg_missing"}', tool_call_id="expired")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: "auto"
    asyncio.run(ui.prepare_run(body("确认过期提议", target_draft_ids=[draft_id])).stream(lambda _: None))


def test_estimate_range_boundaries_and_invalid_inputs():
    app, draft_id = seed_draft()
    _, args = proposal(app, draft_id)
    item = PackageEstimatesRequest.model_validate(args).estimates[0]
    policy = {"max_edge_cm": "60", "max_sum_cm": "90", "max_g": "500"}
    def status(width, height, weight="0.5"):
        return _size_check(item, {"width_cm": width, "height_cm": height, "weight_kg": weight}, policy)
    assert "整个区间符合" in status(25, 30)
    assert "跨过" in status(26, 30)
    assert "整个区间超过" in status(31, 30)
    assert "毛重" in status(26, 30, "0.501")
    with pytest.raises(ValidationError):
        EdgeEstimate(low=32, suggested=31, high=35)
    with pytest.raises(ValidationError):
        PackageEstimatesRequest.model_validate({**args, "estimates": args["estimates"] * 2})


def test_preview_keeps_missing_facts_and_cannot_create_applicable_prices():
    app, draft_id = seed_draft()
    product, args = proposal(app, draft_id)
    draft = deepcopy(app.products.draft_record(draft_id))
    result = draft_package_estimates_preview(PackageFreightPreviewRequest.model_validate(args),
                                             PackageEstimateScope(app.products, app.tariffs.load))
    assert len(result.scenarios) == 2
    for endpoint in result.scenarios:
        assert not endpoint.quotes
        assert any("包装重量" in message for message in endpoint.errors)
    assert app.db.load_product_model(product["product_id"]) == product
    assert app.products.draft_record(draft_id) == draft


def _make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (200, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _seed_bundle_only_container_draft(app, *, extra_gallery_count: int = 8):
    """构造仅勾选组合 SKU、尺寸原图挂在未勾选原子子 SKU 上的容器商品草稿。"""
    product_id = "prod_jar_bundle"
    app.paths.source_dir.mkdir(parents=True, exist_ok=True)
    pool = []
    for idx in range(extra_gallery_count):
        rel = f"data/images/source/{product_id}_gal_{idx}.jpg"
        (app.paths.app_dir / rel).write_bytes(_make_jpeg_bytes((220, 220, 220)))
        pool.append({
            "id": f"src_gal_{idx}",
            "url": f"https://img.example.com/gal_{idx}.jpg",
            "path": rel,
            "usage": "detail" if idx >= extra_gallery_count - 2 else "main" if idx == 0 else "other",
            "is_main": idx == 0,
            "origin": "source",
            "status": "ready",
            "width": 800,
            "height": 800,
        })
    for asset_id, color in (("src_sku_25l", (255, 200, 180)), ("src_sku_175l", (180, 210, 255))):
        rel = f"data/images/source/{product_id}_{asset_id}.jpg"
        (app.paths.app_dir / rel).write_bytes(_make_jpeg_bytes(color, (640, 640)))
        pool.append({
            "id": asset_id,
            "url": f"https://img.example.com/{asset_id}.jpg",
            "path": rel,
            "usage": "other",
            "is_main": False,
            "origin": "source",
            "status": "ready",
            "width": 640,
            "height": 640,
        })
    saved = app.products.save_product({
        "product_id": product_id,
        "name": "五谷杂粮米桶面粉密封罐防虫防潮米缸储存大米容器食品级收纳盒",
        "source": {
            "platform": "1688",
            "title": "五谷杂粮米桶面粉密封罐防虫防潮米缸储存大米容器食品级收纳盒",
            "image_pool": pool,
        },
        "sku_items": [
            {
                "id": "sku-25l",
                "active": True,
                "name": "2.5L",
                "options": {"规格": "2.5L"},
                "cost_cny": "9.5",
                "supplier_stock": "50",
                "image_asset_id": "src_sku_25l",
                "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.35"},
            },
            {
                "id": "sku-175l",
                "active": True,
                "name": "1.75L",
                "options": {"规格": "1.75L"},
                "cost_cny": "7.5",
                "supplier_stock": "50",
                "image_asset_id": "src_sku_175l",
                "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.28"},
            },
            {
                "id": "bundle-mix-6",
                "active": True,
                # 故意用带笔误的显示名，验证服务端按 bundle_components 真实构成（2.5L×3 + 1.75L×3 = 12.75L）计算。
                "name": "3.5L*3+1.75*3",
                "options": {"规格": "3.5L*3+1.75*3"},
                "bundle_components": [
                    {"sku_id": "sku-25l", "quantity": 3},
                    {"sku_id": "sku-175l", "quantity": 3},
                ],
                "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": ""},
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "draft_jar_bundle",
                "platform": "yandex",
                "site": "RU",
                "sku_items": [
                    {"sku_id": "sku-25l", "selected": False},
                    {"sku_id": "sku-175l", "selected": False},
                    {"sku_id": "bundle-mix-6", "selected": True},
                ],
            },
        },
    })
    return saved, saved["drafts"]["yandex"]["draft_id"]


def test_product_image_read_prioritizes_unselected_bundle_child_skus_and_locates_in_contact_sheet(monkeypatch):
    """仅选组合 SKU 时，product_image_read 置顶未勾选子 SKU 原图，mode=locate 单次联系表网格快筛。"""
    app, _ = seed_draft()
    saved, draft_id = _seed_bundle_only_container_draft(app, extra_gallery_count=18)
    vision_config = {
        "ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
        "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}},
    }
    scope = ImageCapabilityScope(context=app, chat_config=vision_config)
    execution = AiExecutionContext.create(
        budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "conv-locate"},
    )

    listed = product_image_read(
        ProductImageReadRequest(product_id=saved["product_id"], draft_id=draft_id),
        scope,
        execution,
    )
    assert [row.asset_id for row in listed.images[:2]] == ["src_sku_25l", "src_sku_175l"]
    assert listed.images[0].sku_names == ["2.5L"]
    assert listed.images[0].bundle_sku_ids == ["bundle-mix-6"]
    assert listed.images[0].width == 640 and listed.images[0].height == 640
    assert listed.images[1].sku_names == ["1.75L"]
    assert listed.images[1].bundle_sku_ids == ["bundle-mix-6"]

    seen_calls = []

    def fake_vision(messages, _info):
        parts = messages[0].parts[0].content
        seen_calls.append(parts)
        return ModelResponse(parts=[TextPart("1. #01 (src_sku_25l) 与 #02 (src_sku_175l) 含尺寸标注。")])

    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda model, **kwargs: PydanticModelBinding(
            model=FunctionModel(fake_vision),
            model_settings={},
            model_id="vision",
            model_name="vision",
            provider_id="test",
            provider_family="test",
            api_style="test",
        ),
    )

    located = product_image_read(
        ProductImageReadRequest(product_id=saved["product_id"], draft_id=draft_id, mode="locate"),
        scope,
        execution,
    )
    assert len(seen_calls) == 1
    # 20 张候选图拼成 2 张联系表（16 + 4），一次视觉请求发送，首图块就是两张子 SKU 原图。
    prompt_text = seen_calls[0][0]
    binary_sheets = seen_calls[0][1:]
    assert len(binary_sheets) == 2
    assert "#01: asset_id=src_sku_25l" in prompt_text and "SKU=2.5L" in prompt_text
    assert "#02: asset_id=src_sku_175l" in prompt_text and "SKU=1.75L" in prompt_text
    for sheet in binary_sheets:
        with Image.open(io.BytesIO(sheet.data)) as img:
            assert img.format == "JPEG"
            assert img.width > 500 and img.height > 300
    assert located.scanned_asset_ids[:2] == ["src_sku_25l", "src_sku_175l"]
    assert len(located.scanned_asset_ids) == 20
    assert "src_sku_25l" in app.pricing_cache.get_read_product_images("conv-locate", saved["product_id"])


def test_propose_guardrail_blocks_unread_bundle_child_source_images_until_read_or_located(monkeypatch):
    """仅选组合 SKU 且图片在未勾选子 SKU 时，未读子 SKU 原图必须被阻断；读图或 locate 后放行。"""
    app, _ = seed_draft()
    saved, draft_id = _seed_bundle_only_container_draft(app, extra_gallery_count=4)
    vision_config = {
        "ai_models": [{"id": "vision", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
        "ai_use_case_bindings": {"global.chat": {"model_id": "vision"}},
    }
    img_scope = ImageCapabilityScope(context=app, chat_config=vision_config)
    pkg_scope = PackageEstimateScope(
        app.products,
        app.tariffs.load,
        proposals=app.pricing_cache.package_proposals,
        vision_available=lambda: True,
        read_images_loader=lambda conv_id, prod_id: _read_product_images_in_conversation(app, conv_id, prod_id),
    )
    execution = AiExecutionContext.create(
        budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": "conv-guard"},
    )
    valid_req = PackageEstimatesProposeRequest.model_validate({
        "draft_id": draft_id,
        "expected_product_updated_at": saved["updated_at"],
        "estimates": [{
            "sku_id": "bundle-mix-6",
            "dimensions": {
                "length_cm": {"low": 33, "suggested": 34, "high": 36},
                "width_cm": {"low": 33, "suggested": 34, "high": 36},
                "height_cm": {"low": 30, "suggested": 31, "high": 33},
            },
            "basis": "按 2.5L(17.2×10.7×29.2cm)×3 + 1.75L(17.2×10.7×21.2cm)×3 并排装箱加外箱余量估算。",
        }],
    })

    # 1. 读图前必须被阻断并准确点出两张未勾选子 SKU 的 asset_id。
    with pytest.raises(BusinessCapabilityError) as unread_exc:
        draft_package_estimates_propose(valid_req, pkg_scope, execution)
    assert unread_exc.value.code == "UNREAD_SKU_SOURCE_IMAGES"
    assert unread_exc.value.retryable is True
    assert set(unread_exc.value.details["unread_asset_ids"]) == {"src_sku_25l", "src_sku_175l"}

    # 2. 非视觉模型不阻断。
    non_vision_scope = PackageEstimateScope(
        app.products,
        app.tariffs.load,
        proposals=app.pricing_cache.package_proposals,
        vision_available=lambda: False,
        read_images_loader=lambda conv_id, prod_id: _read_product_images_in_conversation(app, conv_id, prod_id),
    )
    assert draft_package_estimates_propose(valid_req, non_vision_scope, execution).sku_count == 1

    # 3. 仅读了 1 张子 SKU 原图仍提示剩下 1 张未读；读完两张（或 locate）后顺利放行。
    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda model, **kwargs: PydanticModelBinding(
            model=FunctionModel(lambda messages, _info: ModelResponse(parts=[TextPart("172x107x292mm")])),
            model_settings={},
            model_id="vision",
            model_name="vision",
            provider_id="test",
            provider_family="test",
            api_style="test",
        ),
    )
    product_image_read(
        ProductImageReadRequest(product_id=saved["product_id"], asset_id="src_sku_25l", question="读尺寸"),
        img_scope,
        execution,
    )
    with pytest.raises(BusinessCapabilityError) as partial_exc:
        draft_package_estimates_propose(valid_req, pkg_scope, execution)
    assert partial_exc.value.details["unread_asset_ids"] == ["src_sku_175l"]

    product_image_read(
        ProductImageReadRequest(product_id=saved["product_id"], asset_id="src_sku_175l", question="读尺寸"),
        img_scope,
        execution,
    )
    proposed = draft_package_estimates_propose(valid_req, pkg_scope, execution)
    assert proposed.sku_count == 1


def test_propose_capacity_volume_sanity_check_catches_underestimates_without_false_positives():
    """容积物理自检：拦截小于标称容积下限的刚性容器与组合估算，同时放行折叠/背包/可套叠/服装尺码。"""
    app, _ = seed_draft()
    saved, draft_id = _seed_bundle_only_container_draft(app, extra_gallery_count=1)
    # 选中单品 2.5L 与组合 SKU 一起验证。
    saved["drafts"]["yandex"]["sku_items"] = [
        {"sku_id": "sku-25l", "selected": True},
        {"sku_id": "sku-175l", "selected": False},
        {"sku_id": "bundle-mix-6", "selected": True},
    ]
    saved = app.products.save_product(saved)
    draft_id = saved["drafts"]["yandex"]["draft_id"]
    scope = PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals)

    # 1. 复现历史误判：2.5L 带盖储物罐猜 12×10×22 = 2640 cm³（仅 1.056×），必须拦截。
    with pytest.raises(BusinessCapabilityError) as small_single:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "sku-25l",
                    "dimensions": {
                        "length_cm": {"low": 11, "suggested": 12, "high": 14},
                        "width_cm": {"low": 9, "suggested": 10, "high": 11},
                        "height_cm": {"low": 20, "suggested": 22, "high": 25},
                    },
                    "basis": "按 2.5L 粗估",
                }],
            }),
            scope,
        )
    assert small_single.value.code == "PACKAGE_ESTIMATE_VOLUME_TOO_SMALL"
    assert small_single.value.details["violations"][0]["rated_capacity_ml"] == 2500.0

    # 2. 组合 SKU（真实子件 2.5L×3 + 1.75L×3 = 12.75L，无视名称笔误 3.5L）：25×22×24 = 13200 cm³（1.035× < 1.12×）必须拦截。
    with pytest.raises(BusinessCapabilityError) as small_bundle:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "bundle-mix-6",
                    "dimensions": {
                        "length_cm": {"low": 24, "suggested": 25, "high": 27},
                        "width_cm": {"low": 20, "suggested": 22, "high": 24},
                        "height_cm": {"low": 22, "suggested": 24, "high": 26},
                    },
                    "basis": "六件装箱估算",
                }],
            }),
            scope,
        )
    assert small_bundle.value.code == "PACKAGE_ESTIMATE_VOLUME_TOO_SMALL"
    assert small_bundle.value.details["violations"][0]["rated_capacity_ml"] == 12750.0

    # 3. 写明可套叠装箱的多件套装只需超过单件容积下限（2.5L * 1.12 = 2800 cm³），允许通过。
    nested_ok = draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({
            "draft_id": draft_id,
            "expected_product_updated_at": saved["updated_at"],
            "require_full_coverage": False,
            "estimates": [{
                "sku_id": "bundle-mix-6",
                "dimensions": {
                    "length_cm": {"low": 20, "suggested": 22, "high": 24},
                    "width_cm": {"low": 15, "suggested": 16, "high": 18},
                    "height_cm": {"low": 28, "suggested": 30, "high": 32},
                },
                "basis": "开放桶身可套叠装箱，叠放后总高约 30 cm",
            }],
        }),
        scope,
    )
    assert nested_ok.sku_count == 1

    # 4. 仅按颜色分 SKU 的单一容量刚性容器（标题含 5L 长方形储物桶）：3600 cm³ 拦截，9000 cm³ 通过。
    color_saved = app.products.save_product({
        "product_id": "prod_5l_bucket",
        "name": "5L 长方形食品级储物桶带盖",
        "source": {"platform": "1688", "title": "5L 长方形食品级储物桶带盖", "image_pool": []},
        "sku_items": [
            {
                "id": "sku-white",
                "active": True,
                "name": "米白色",
                "options": {"颜色": "米白色"},
                "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.4"},
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "draft_5l",
                "platform": "yandex",
                "site": "RU",
                "sku_items": [{"sku_id": "sku-white", "selected": True}],
            },
        },
    })
    color_draft_id = color_saved["drafts"]["yandex"]["draft_id"]
    with pytest.raises(BusinessCapabilityError) as bucket_small:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": color_draft_id,
                "expected_product_updated_at": color_saved["updated_at"],
                "estimates": [{
                    "sku_id": "sku-white",
                    "dimensions": {
                        "length_cm": {"low": 14, "suggested": 15, "high": 16},
                        "width_cm": {"low": 11, "suggested": 12, "high": 13},
                        "height_cm": {"low": 18, "suggested": 20, "high": 22},
                    },
                    "basis": "5L 储物桶估算",
                }],
            }),
            scope,
        )
    assert bucket_small.value.code == "PACKAGE_ESTIMATE_VOLUME_TOO_SMALL"
    assert draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({
            "draft_id": color_draft_id,
            "expected_product_updated_at": color_saved["updated_at"],
            "estimates": [{
                "sku_id": "sku-white",
                "dimensions": {
                    "length_cm": {"low": 24, "suggested": 25, "high": 27},
                    "width_cm": {"low": 17, "suggested": 18, "high": 20},
                    "height_cm": {"low": 19, "suggested": 20, "high": 22},
                },
                "basis": "5L 长方形储物桶含盖与外箱余量估算",
            }],
        }),
        scope,
    ).sku_count == 1

    # 5. 折叠水桶、双肩包与服装 L/2XL 码均不得误报。
    for prod_id, title, sku_name in (
        ("prod_fold_bucket", "10L 户外折叠水桶", "10L 蓝色"),
        ("prod_backpack", "30L 户外双肩包", "30L 黑色"),
        ("prod_tshirt", "纯棉短袖T恤", "白色 2XL"),
    ):
        item_saved = app.products.save_product({
            "product_id": prod_id,
            "name": title,
            "source": {"platform": "1688", "title": title, "image_pool": []},
            "sku_items": [{
                "id": "sku-1",
                "active": True,
                "name": sku_name,
                "options": {"规格": sku_name},
                "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.3"},
            }],
            "drafts": {
                "yandex": {
                    "draft_id": f"draft_{prod_id}",
                    "platform": "yandex",
                    "site": "RU",
                    "sku_items": [{"sku_id": "sku-1", "selected": True}],
                },
            },
        })
        item_draft_id = item_saved["drafts"]["yandex"]["draft_id"]
        assert draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": item_draft_id,
                "expected_product_updated_at": item_saved["updated_at"],
                "estimates": [{
                    "sku_id": "sku-1",
                    "dimensions": {
                        "length_cm": {"low": 24, "suggested": 25, "high": 28},
                        "width_cm": {"low": 18, "suggested": 20, "high": 22},
                        "height_cm": {"low": 3, "suggested": 4, "high": 5},
                    },
                    "basis": "折叠/平铺包装估算",
                }],
            }),
            scope,
        ).sku_count == 1


def test_propose_guardrail_recovers_from_persisted_history_and_checks_gallery_only_products():
    """重启清空进程缓存后从原生历史恢复已读记录；无 SKU 绑图但有详情原图时同样禁止盲猜。"""
    from pydantic_ai.messages import ModelRequest

    app, _ = seed_draft()
    saved, draft_id = _seed_bundle_only_container_draft(app, extra_gallery_count=2)
    conv_id = "conv-persisted-history"
    # 模拟持久化原生历史（含 run_code 嵌套回执）记录了 locate 扫描过的两张子 SKU 原图。
    app.pydantic_messages.save(
        conv_id,
        [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="run_code",
                        tool_call_id="code-1",
                        content={"ok": True},
                        metadata={
                            "code_mode": True,
                            "tool_returns": {
                                "nested-1": {
                                    "tool_name": "product_image_read",
                                    "tool_call_id": "code-1__1",
                                    "content": {
                                        "product_id": saved["product_id"],
                                        "scanned_asset_ids": ["src_sku_25l", "src_sku_175l"],
                                        "images": [],
                                        "content": "定位到 #01/#02",
                                    },
                                }
                            },
                        },
                    )
                ]
            )
        ],
    )
    pkg_scope = PackageEstimateScope(
        app.products,
        app.tariffs.load,
        proposals=app.pricing_cache.package_proposals,
        vision_available=lambda: True,
        read_images_loader=lambda cid, pid: _read_product_images_in_conversation(app, cid, pid),
    )
    execution = AiExecutionContext.create(
        budget_profile="test", timeout_seconds=60, business_scope={"conversation_id": conv_id},
    )
    req = PackageEstimatesProposeRequest.model_validate({
        "draft_id": draft_id,
        "expected_product_updated_at": saved["updated_at"],
        "estimates": [{
            "sku_id": "bundle-mix-6",
            "dimensions": {
                "length_cm": {"low": 33, "suggested": 34, "high": 36},
                "width_cm": {"low": 33, "suggested": 34, "high": 36},
                "height_cm": {"low": 30, "suggested": 31, "high": 33},
            },
            "basis": "已精读两张子 SKU 尺寸原图并按并排装箱估算。",
        }],
    })
    # 进程缓存为空但原生历史已有记录 → 顺利通过。
    assert app.pricing_cache.get_read_product_images(conv_id, saved["product_id"]) == set()
    assert draft_package_estimates_propose(req, pkg_scope, execution).sku_count == 1

    # 无 SKU 绑图、仅有图库/详情原图的商品：未读任何图前阻断，读图后放行。
    rel = "data/images/source/gallery_only_0.jpg"
    (app.paths.app_dir / rel).write_bytes(_make_jpeg_bytes((200, 200, 200)))
    gal_saved = app.products.save_product({
        "product_id": "prod_gallery_only",
        "name": "桌面收纳架",
        "source": {
            "platform": "1688",
            "title": "桌面收纳架",
            "image_pool": [{
                "id": "src_detail_only",
                "url": "https://img.example.com/detail_only.jpg",
                "path": rel,
                "usage": "detail",
                "is_main": True,
                "origin": "source",
                "status": "ready",
            }],
        },
        "sku_items": [{
            "id": "sku-only",
            "active": True,
            "name": "标准款",
            "package_dimensions": {"length_cm": "", "width_cm": "", "height_cm": "", "weight_kg": "0.5"},
        }],
        "drafts": {
            "yandex": {
                "draft_id": "draft_gallery_only",
                "platform": "yandex",
                "site": "RU",
                "sku_items": [{"sku_id": "sku-only", "selected": True}],
            },
        },
    })
    gal_draft_id = gal_saved["drafts"]["yandex"]["draft_id"]
    gal_req = PackageEstimatesProposeRequest.model_validate({
        "draft_id": gal_draft_id,
        "expected_product_updated_at": gal_saved["updated_at"],
        "estimates": [{
            "sku_id": "sku-only",
            "dimensions": {
                "length_cm": {"low": 25, "suggested": 28, "high": 30},
                "width_cm": {"low": 18, "suggested": 20, "high": 22},
                "height_cm": {"low": 10, "suggested": 12, "high": 14},
            },
            "basis": "按详情图估算",
        }],
    })
    with pytest.raises(BusinessCapabilityError) as gal_exc:
        draft_package_estimates_propose(gal_req, pkg_scope, execution)
    assert gal_exc.value.code == "UNREAD_SKU_SOURCE_IMAGES"
    app.pricing_cache.record_read_product_images(conv_id, gal_saved["product_id"], ["src_detail_only"])
    assert draft_package_estimates_propose(gal_req, pkg_scope, execution).sku_count == 1

    # ProductImageReadRequest 参数组合校验。
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="read")
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="locate", asset_id="src_1")
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="list", asset_ids=["src_1"])
