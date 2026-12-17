"""包装估算覆盖原生人工确认、失效控制、毛重/覆盖、容积自检和区间试算。"""
import asyncio
from copy import deepcopy
import io
import json

from PIL import Image
import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, TextPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
from erp_web.runtime_units.package_estimate_capabilities import (
    CONFIRM,
    PROPOSE,
    _prepare_review,
    _size_check,
    draft_package_estimates_confirm,
    draft_package_estimates_preview,
    draft_package_estimates_propose,
    PackageEstimateScope,
)
from erp_web.schemas.package_estimates import (
    EdgeEstimate,
    PackageEstimatesConfirmRequest,
    PackageEstimatesProposeRequest,
    PackageEstimatesRequest,
    PackageFreightPreviewRequest,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.image_capabilities import ProductImageReadRequest
from erp_web.services import ai_direct_request_service
from erp_web.services.ai_model_factory import PydanticModelBinding
from erp_web.services.capability_errors import BusinessCapabilityError
from tests.ai_code_mode_helpers import business_returns, discovering_tools, python_call
from tests.test_draft_edit_capabilities import seed_draft
from tests.test_native_agent_integration import CONVERSATION, body, service


@pytest.mark.parametrize("vision,complete", [(True, False), (False, False), (True, True)])
def test_draft_page_preloads_reader_and_discovers_package_tools_by_name(tmp_path, vision, complete):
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
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args=json.dumps({"queries": [
                "draft_package_estimates_preview", "product_sku_facts_update", "product_image_read", CONFIRM,
            ]}), tool_call_id="find-package")}
            return
        yield "已核对工具。"

    caps = ["chat", "tool_calling"] + (["image_understanding"] if vision else [])
    config = {"ai_models": [{"id": "test", "capabilities": caps}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app, chat_config=config))
    run = ui.prepare_run(body("准备这个草稿", page_context={"page": "draft_editor", "draft_id": draft_id}))
    asyncio.run(run.stream(lambda _: None))
    first, found = seen
    package = {CONFIRM, "draft_package_estimates_preview", "product_sku_facts_update"}
    assert "draft_attributes_read" in first
    assert not first & (package | {"product_image_read", "product_read"})
    assert package <= found
    assert ("product_image_read" in found) == vision


@pytest.mark.parametrize("via_python", [False, True])
def test_pricing_error_does_not_preload_package_tools_without_page_or_target(tmp_path, via_python):
    app, draft_id = seed_draft()
    seen = []
    receipts = []

    async def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        seen.append(names)
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_pricing_preview"]}', tool_call_id="find")}
        elif len(seen) == 2:
            call = python_call if via_python else DeltaToolCall
            yield {0: call(name="draft_pricing_preview", json_args=json.dumps({"draft_id": draft_id}), tool_call_id="price")}
        else:
            receipts.extend(business_returns(messages))
            yield "已收到包装资料缺项。"
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(ui.prepare_run(body("核价")).stream(lambda _: None))
    assert receipts[0].content["error"]["code"] == "PRICING_INPUT_INVALID"
    assert len(seen) == 3 and all(CONFIRM not in names for names in seen[:2])
    assert not {CONFIRM, "draft_package_estimates_preview", "product_read"} & seen[2]


def test_discovered_package_tool_survives_reply_without_expanding_the_group(tmp_path):
    app, _ = seed_draft()
    seen = []

    async def model(messages, info):
        seen.append({tool.name for tool in info.function_tools})
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args=json.dumps({"queries": [PROPOSE]}),
                                    tool_call_id="find-proposal")}
        else:
            yield "已找到提议工具。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(ui.prepare_run(body("检查包装估算能力", message_id="m1")).stream(lambda _: None))
    asyncio.run(ui.prepare_run(body("继续", message_id="m2")).stream(lambda _: None))
    first, found, resumed = seen
    assert PROPOSE not in first
    assert PROPOSE in found and PROPOSE in resumed
    assert not {CONFIRM, "draft_package_estimates_preview", "product_read"} & (found | resumed)


def proposal(app, draft_id):
    product = app.db.load_product_model(app.products.draft_record(draft_id)["product_id"])
    return product, {
        "draft_id": draft_id, "expected_product_updated_at": product["updated_at"], "estimates": [{
            "sku_id": "sku-0", "dimensions": {"length_cm": {"low": 30, "suggested": 32, "high": 35}},
            "basis": "该 SKU 图标注本体长 28 cm，预计两端合计预留 2–7 cm。",
        }],
    }


def test_proposal_does_not_require_pre_reading_all_images_when_facts_suffice():
    """已有可靠依据时，不要求先读完全部关联图片即可生成包装估算提议。"""
    app, draft_id = seed_draft()
    product, _ = proposal(app, draft_id)
    product["sku_items"] = [
        {"id": f"sku-{i}", "active": True, "name": f"规格{i}", "image_asset_id": f"src-{i}",
         "package_dimensions": {"weight_kg": "0.1"}}
        for i in range(17)
    ]
    product["source"]["image_pool"] = [
        {"id": f"src-{i}", "url": f"https://img.example.com/{i}.jpg", "origin": "source", "status": "ready"}
        for i in range(17)
    ]
    for draft in product["drafts"].values():
        draft["sku_items"] = [{"sku_id": f"sku-{i}", "selected": True} for i in range(17)]
    saved = app.products.save_product(product)
    scope = PackageEstimateScope(app.products, app.tariffs.load)
    execution = AiExecutionContext.create(timeout_seconds=None, budget_profile="test",
                                          business_scope={"conversation_id": "conv-on-demand-images"})
    request = PackageEstimatesProposeRequest.model_validate({
        "draft_id": draft_id, "expected_product_updated_at": saved["updated_at"],
        "estimates": [{"sku_id": f"sku-{i}", "basis": "来源规格表已标明外盒尺寸，未逐张读图。",
                       "dimensions": {key: {"low": 9, "suggested": 10, "high": 11}
                                      for key in ("length_cm", "width_cm", "height_cm")}}
                      for i in range(17)],
    })
    result = draft_package_estimates_propose(request, scope, execution)
    assert result.sku_count == 17 and result.proposal_id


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
    assert row["package_estimates"]["length_cm"] == {**args["estimates"][0]["dimensions"]["length_cm"], "basis": args["estimates"][0]["basis"], "origin": "ai"}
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
    assert row["package_estimates"]["length_cm"] == {**args["estimates"][0]["dimensions"]["length_cm"], "basis": args["estimates"][0]["basis"], "origin": "ai"}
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


def test_weight_estimation_overwrite_summary_and_unit_sanity(tmp_path):
    """毛重估算、普通 SKU 覆盖旧值审批摘要、规范化保留估算标记与物理密度自检。"""
    app, draft_id = seed_draft()
    product, _ = proposal(app, draft_id)
    product["sku_items"][0]["package_dimensions"] = {
        "length_cm": "20", "width_cm": "15", "height_cm": "10", "weight_kg": "",
    }
    product["sku_items"][1]["package_dimensions"] = {
        "length_cm": "12", "width_cm": "10", "height_cm": "8", "weight_kg": "0.5",
    }
    for extra_sku in product["sku_items"][2:]:
        extra_sku["package_dimensions"] = {
            **extra_sku.get("package_dimensions", {}),
            "weight_kg": "0.3",
        }
    saved = app.products.save_product(product)
    scope = PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals)

    # 1. 把 350g 误当成 350kg（密度 > 25 g/cm³）必须被拦截。
    with pytest.raises(BusinessCapabilityError) as bad_density:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "sku-0",
                    "dimensions": {"weight_kg": {"low": 300, "suggested": 350, "high": 400}},
                    "basis": "净重 300g + 包材 50g（误填为 kg）",
                }],
            }),
            scope,
        )
    assert bad_density.value.code == "PACKAGE_ESTIMATE_MEASUREMENT_SUSPICIOUS"

    # 2. 边长 < 0.1 cm 必须拦截。
    with pytest.raises(BusinessCapabilityError) as tiny_edge:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "sku-0",
                    "allow_overwrite": True,
                    "dimensions": {"height_cm": {"low": 0.02, "suggested": 0.05, "high": 0.08}},
                    "basis": "误将 0.5mm 膜厚直接填为外包装高",
                }],
            }),
            scope,
        )
    assert tiny_edge.value.code == "PACKAGE_ESTIMATE_MEASUREMENT_SUSPICIOUS"

    # 3. 未传 allow_overwrite 时拒绝覆盖普通 SKU 已有毛重。
    with pytest.raises(BusinessCapabilityError) as exists_exc:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "sku-1",
                    "dimensions": {"weight_kg": {"low": 0.55, "suggested": 0.6, "high": 0.65}},
                    "basis": "旧值 0.5kg 为净重，加纸箱约 0.1kg",
                }],
            }),
            scope,
        )
    assert exists_exc.value.code == "PACKAGE_DIMENSION_EXISTS"

    # 4. 补齐 sku-0 毛重 + 覆盖纠正 sku-1 毛重：审批摘要须提示覆盖数，确认后保存并保留估算标记。
    proposed = draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({
            "draft_id": draft_id,
            "expected_product_updated_at": saved["updated_at"],
            "estimates": [
                {
                    "sku_id": "sku-0",
                    "dimensions": {"weight_kg": {"low": 0.35, "suggested": 0.4, "high": 0.45}},
                    "basis": "本体 320g + 瓦楞盒约 80g",
                },
                {
                    "sku_id": "sku-1",
                    "allow_overwrite": True,
                    "dimensions": {"weight_kg": {"low": 0.55, "suggested": 0.6, "high": 0.65}},
                    "basis": "旧值 0.5kg 为净重，含包装箱重约 0.6kg",
                },
            ],
        }),
        scope,
    )
    snapshot = _prepare_review(PackageEstimatesConfirmRequest(proposal_id=proposed.proposal_id), scope)
    assert "其中 1 个规格将覆盖已有值" in snapshot.summary
    overwrite_items = [
        item for group in snapshot.canonical_payload["review"]["groups"]
        for item in group["items"] if item.get("previous_dimensions")
    ]
    assert len(overwrite_items) == 1
    assert overwrite_items[0]["sku_id"] == "sku-1"
    assert overwrite_items[0]["previous_dimensions"] == {"weight_kg": "0.5"}

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM for msg in messages for part in msg.parts):
            yield "毛重估算已保存。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args=json.dumps({"proposal_id": proposed.proposal_id}), tool_call_id="confirm-w")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: "auto"
    asyncio.run(ui.prepare_run(body("确认毛重", target_draft_ids=[draft_id])).stream(lambda _: None))
    reloaded = app.db.load_product_model(saved["product_id"])
    assert reloaded["sku_items"][0]["package_dimensions"]["weight_kg"] == "0.4"
    assert reloaded["sku_items"][0]["package_estimates"]["weight_kg"]["suggested"] == 0.4
    assert reloaded["sku_items"][1]["package_dimensions"]["weight_kg"] == "0.6"
    assert reloaded["sku_items"][1]["package_estimates"]["weight_kg"]["suggested"] == 0.6
    # 人工改掉 sku-1 毛重后仅移除该字段估算标记。
    app.products.update_product_sku_facts({
        "product_id": reloaded["product_id"],
        "expected_updated_at": reloaded["updated_at"],
        "changes": [{"sku_id": "sku-1", "package_dimensions": {"weight_kg": 0.72}}],
    })
    after_manual = app.db.load_product_model(saved["product_id"])
    assert "package_estimates" not in after_manual["sku_items"][1]
    assert "weight_kg" in after_manual["sku_items"][0]["package_estimates"]


def test_bundle_weight_estimation_targets_atomic_children_without_setting_weight_override(tmp_path):
    """组合 SKU 不允许直接估算毛重以免冻结 weight_override；应对原子子 SKU 估算并由系统自动求和派生。"""
    app, _ = seed_draft()
    saved, draft_id = _seed_bundle_only_container_draft(app, extra_gallery_count=1)
    # 清空两个未勾选原子子 SKU 的毛重，使组合 SKU 自动派生毛重为空。
    saved["sku_items"][0]["package_dimensions"]["weight_kg"] = ""
    saved["sku_items"][1]["package_dimensions"]["weight_kg"] = ""
    saved = app.products.save_product(saved)
    scope = PackageEstimateScope(app.products, app.tariffs.load, proposals=app.pricing_cache.package_proposals)

    # 1. 直接对组合 SKU 提议毛重必须被拒绝。
    with pytest.raises(BusinessCapabilityError) as bundle_exc:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "require_full_coverage": False,
                "estimates": [{
                    "sku_id": "bundle-mix-6",
                    "dimensions": {"weight_kg": {"low": 1.8, "suggested": 2.0, "high": 2.2}},
                    "basis": "六件组合估重",
                }],
            }),
            scope,
        )
    assert bundle_exc.value.code == "PACKAGE_ESTIMATE_BUNDLE_WEIGHT"

    # 2. 只补 1 个子 SKU 时 require_full_coverage 准确报出剩余缺失子 SKU。
    with pytest.raises(BusinessCapabilityError) as missing_child:
        draft_package_estimates_propose(
            PackageEstimatesProposeRequest.model_validate({
                "draft_id": draft_id,
                "expected_product_updated_at": saved["updated_at"],
                "estimates": [{
                    "sku_id": "sku-25l",
                    "dimensions": {"weight_kg": {"low": 0.32, "suggested": 0.35, "high": 0.4}},
                    "basis": "2.5L 罐净重 280g + 包装 70g",
                }],
            }),
            scope,
        )
    assert missing_child.value.code == "PACKAGE_ESTIMATE_INCOMPLETE"
    assert [row["sku_id"] for row in missing_child.value.details["missing_skus"]] == ["sku-175l"]

    # 3. 同时估算两个未勾选原子子 SKU 毛重并确认保存，组合 SKU 自动求和派生且不冻结 weight_override。
    proposed = draft_package_estimates_propose(
        PackageEstimatesProposeRequest.model_validate({
            "draft_id": draft_id,
            "expected_product_updated_at": saved["updated_at"],
            "estimates": [
                {
                    "sku_id": "sku-25l",
                    "dimensions": {"weight_kg": {"low": 0.32, "suggested": 0.35, "high": 0.4}},
                    "basis": "2.5L 罐净重 280g + 包装 70g",
                },
                {
                    "sku_id": "sku-175l",
                    "dimensions": {"weight_kg": {"low": 0.25, "suggested": 0.28, "high": 0.32}},
                    "basis": "1.75L 罐净重 220g + 包装 60g",
                },
            ],
        }),
        scope,
    )

    @discovering_tools(CONFIRM)
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == CONFIRM for msg in messages for part in msg.parts):
            yield "子 SKU 毛重估算已保存。"
        else:
            yield {0: DeltaToolCall(name=CONFIRM, json_args=json.dumps({"proposal_id": proposed.proposal_id}), tool_call_id="confirm-children")}

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    ui.chat_service.approval_mode_reader = lambda: "auto"
    asyncio.run(ui.prepare_run(body("保存子件毛重", target_draft_ids=[draft_id])).stream(lambda _: None))
    reloaded = app.db.load_product_model(saved["product_id"])
    by_id = {row["id"]: row for row in reloaded["sku_items"]}
    assert by_id["bundle-mix-6"]["package_dimensions"]["weight_kg"] == "1.89"  # 0.35*3 + 0.28*3
    assert "weight_override" not in by_id["bundle-mix-6"]


def test_size_check_evaluates_proposed_weight_interval():
    """_size_check 须结合本次提议的 weight_kg 上下限判定轻小件门槛。"""
    app, draft_id = seed_draft()
    _, args = proposal(app, draft_id)
    policy = {"max_edge_cm": "60", "max_sum_cm": "90", "max_g": "500"}
    dims = {"width_cm": "20", "height_cm": "20", "weight_kg": "0.2"}

    def check(weight_est):
        req = PackageEstimatesRequest.model_validate({
            **args,
            "estimates": [{
                **args["estimates"][0],
                "dimensions": {**args["estimates"][0]["dimensions"], "weight_kg": weight_est},
            }],
        })
        return _size_check(req.estimates[0], dims, policy)

    assert "整个区间符合" in check({"low": 0.3, "suggested": 0.4, "high": 0.48})
    assert "跨过" in check({"low": 0.42, "suggested": 0.48, "high": 0.55})
    assert "包装毛重" in check({"low": 0.42, "suggested": 0.48, "high": 0.55})
    assert "整个区间已超过" in check({"low": 0.55, "suggested": 0.6, "high": 0.7})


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


def test_product_image_read_request_parameter_validation():
    """ProductImageReadRequest 参数组合校验。"""
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="read")
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="locate", asset_id="src_1")
    with pytest.raises(ValidationError):
        ProductImageReadRequest(product_id="p1", mode="list", asset_ids=["src_1"])


def test_local_preview_covers_all_skus_before_sampling_and_isolates_missing_facts(monkeypatch):
    """复现大批量试算，缺采购成本、无汇率、个别缺重量都不应影响其他规格。"""
    from erp_web.context import get_context
    from erp_web.product_model import default_product_model
    from erp_web.product_model.defaults import default_draft

    app = get_context()
    product = default_product_model()
    product.update(product_id="local-preview-product", name="包装试算餐具")
    draft = default_draft("yandex")
    draft["draft_id"] = "local-preview-83"
    ids = [f"local-{i}" for i in range(83)]
    product["sku_items"] = [
        {"id": sid, "name": f"餐具 {sid}", "active": True, "cost_cny": "",
         "package_dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "8"}}
        for sid in ids
    ]
    draft["sku_items"] = [{"sku_id": sid, "selected": True, "stock": "1"} for sid in ids]
    product["drafts"] = {"yandex": draft}
    saved = app.products.save_product(product)
    loads = []

    def tariff(platform):
        loads.append(platform)
        return {"version": "test-yandex", "content": {
            "platform": "yandex",
            "policies": {"extra_small": {"max_edge_cm": "60", "max_sum_cm": "90", "max_g": "500"}},
            "rules": [
                {"id": "xs", "name": "轻小件", "group": "Extra Small", "step_g": "2", "fixed": "1", "per_g": "0.1"},
                {"id": "a", "name": "普通甲", "group": "Other", "step_g": "1", "fixed": "20", "per_g": "0.1"},
                {"id": "b", "name": "普通乙", "group": "Other", "step_g": "1", "fixed": "90", "per_g": "0.01"},
            ],
        }}

    def preview(weighed):
        request = PackageFreightPreviewRequest(
            draft_id=draft["draft_id"], expected_product_updated_at=saved["updated_at"],
            sku_ids=ids,
            estimates=[
                {"sku_id": sid, "basis": "按包材重量估计", "dimensions": {"weight_kg": {
                    "low": low, "suggested": low, "high": high,
                }}}
                for sid, (low, high) in zip(ids, weighed)
            ],
        )
        return draft_package_estimates_preview(request, PackageEstimateScope(app.products, tariff))

    monkeypatch.setattr(app.exchange_rates, "get_rates", lambda *_a, **_kw: pytest.fail("不应请求汇率"))
    intervals = [(0.499, 0.5)] * 80 + [(0.6, 0.9), (0.4, 0.5), (0.5, 0.501)]
    complete = preview(intervals)
    assert loads == ["yandex"]
    assert all((x.quote_count, len(x.quotes), x.error_count) == (83, 40, 0) for x in complete.scenarios)
    assert [v.sku_id for v in complete.tier_verdicts] == ids
    assert [v.verdict for v in complete.tier_verdicts[-4:]] == ["locked", "route_changed", "amount_changed", "crosses"]
    assert "跨过" in complete.yandex_extra_small_checks[ids[-1]]
    assert complete.tier_verdicts[-1].low_amount == 51
    assert complete.tier_verdicts[-1].high_amount == 70.1
    partial = preview(intervals[:-1])
    assert all((x.quote_count, x.error_count) == (82, 1) for x in partial.scenarios)
    assert partial.tier_verdicts[:-1] == complete.tier_verdicts[:-1]
    assert partial.tier_verdicts[-1].verdict == "unavailable"
    assert "包装重量" in partial.tier_verdicts[-1].reason
    assert app.db.load_product_model(saved["product_id"])["updated_at"] == saved["updated_at"]


def test_local_preview_defers_online_only_markets_and_rejects_other_targets():
    app, draft_id = seed_draft()
    product, args = proposal(app, draft_id)
    args["estimates"][0]["dimensions"].update({
        key: {"low": n, "suggested": n, "high": n}
        for key, n in (("width_cm", 15), ("height_cm", 10), ("weight_kg", 0.5))
    })
    scope = PackageEstimateScope(app.products, lambda _: pytest.fail("在线报价市场不读取本地运费表"))
    request = PackageFreightPreviewRequest.model_validate(args)
    result = draft_package_estimates_preview(request, scope)
    assert len(result.tier_verdicts) == 1
    verdict = result.tier_verdicts[0]
    assert verdict.verdict == "unavailable" and "在线报价" in verdict.reason
    assert all(not endpoint.quotes for endpoint in result.scenarios)
    with pytest.raises(BusinessCapabilityError, match="试算市场"):
        draft_package_estimates_preview(request.model_copy(update={"target_keys": ["yandex:global"]}), scope)
    assert app.db.load_product_model(product["product_id"]) == product
