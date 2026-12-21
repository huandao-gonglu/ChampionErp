"""生产工具目录按需发现，原生历史恢复和业务权限不变。"""

import asyncio
from dataclasses import replace
import json

import pytest
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from pydantic_ai.tools import ToolDefinition

from erp_web.context import get_context
from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.services.ai_tool_discovery import close_search_arguments, match_tool_queries
from tests.ai_code_mode_helpers import business_returns, python_call
from tests.test_draft_edit_capabilities import seed_draft
from tests.test_native_agent_integration import CONVERSATION, binding, body, service, tools


def test_matching_prefers_exact_names_and_supports_chinese():
    corpus = [ToolDefinition(name="draft_read", description="读取草稿"),
              ToolDefinition(name="draft_save", description="保存草稿，先调用 draft_read"),
              ToolDefinition(name="orders_read", description="查询订单")]
    assert match_tool_queries(None, ["draft_read"], corpus) == ["draft_read"]
    assert match_tool_queries(None, ["draft read", "draft_read"], corpus) == ["draft_read"]
    assert match_tool_queries(None, ["订单"], corpus) == ["orders_read"]
    assert match_tool_queries(None, ["draft_read", "draft_save"], corpus) == ["draft_read", "draft_save"]
    assert match_tool_queries(None, ["unknown_tool"], corpus) == []


def test_chinese_compound_query_discovers_copy_tools():
    toolset = build_global_chat_toolset(get_context())
    corpus = [
        ToolDefinition(name=binding.definition.name, description=binding.definition.description)
        for binding in toolset.bindings.values()
    ]
    ranked = match_tool_queries(
        None,
        ["category attributes query 属性定义", "草稿文案生成 描述 description", "draft text"],
        corpus,
    )
    assert {"copy_generate", "copy_generate_batch"} <= set(ranked[:10])
    ranked_guess = match_tool_queries(None, ["draft_text_generate"], corpus)
    assert {"copy_generate", "copy_generate_batch"} <= set(ranked_guess[:10])


@pytest.mark.parametrize("query", ["尺寸重量", "包装信息"])
def test_measurement_queries_find_both_draft_readers(query):
    toolset = build_global_chat_toolset(get_context())
    corpus = [
        ToolDefinition(name=b.definition.name, description=b.definition.description)
        for b in toolset.bindings.values()
    ]
    assert {"draft_attributes_read", "draft_attributes_read_batch"} <= set(match_tool_queries(None, [query], corpus)[:10])


@pytest.mark.parametrize("via_python", [False, True])
def test_image_list_keeps_catalog_stable_and_shares_direct_description(tmp_path, via_python):
    app, draft_id = seed_draft()
    product_id = app.products.draft_record(draft_id)["product_id"]
    steps = []
    receipts = []

    async def model(messages, info):
        steps.append(({t.name: t for t in info.function_tools}, info.instructions or ""))
        if len(steps) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["product_image_read"]}', tool_call_id="find")}
        elif len(steps) == 2:
            call = python_call if via_python else DeltaToolCall
            args = {"product_id": product_id, "draft_id": draft_id, "mode": "list"}
            yield {0: call(name="product_image_read", json_args=json.dumps(args), tool_call_id="images")}
        else:
            receipts.extend(business_returns(messages))
            yield "已读取图片目录。"

    config = {"ai_models": [{"id": "test", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app, chat_config=config))
    asyncio.run(ui.prepare_run(body("只列出图片", page_context={"page": "draft_editor", "draft_id": draft_id})).stream(lambda _: None))
    (initial, _), (found, catalog), (after, _) = steps
    assert set(found) == set(after) == set(initial) | {"product_image_read"}
    assert not {"product_read", "product_sku_facts_update", "draft_package_estimates_preview"} & set(after)
    assert [r.tool_name for r in receipts] == ["product_image_read"]
    assert receipts[0].content["product_id"] == product_id
    image = found["product_image_read"]
    params = image.parameters_json_schema["properties"]
    assert {"list", "locate", "read", "measure"} <= set(params["mode"]["enum"])
    assert params["asset_ids"]["maxItems"] == 24
    assert "measurements" in image.description and "failed_asset_ids" in image.description
    assert image.description.splitlines()[0] not in catalog
    assert "async def product_image_read(" in catalog and "ProductImageReadResult" in catalog


def test_agent_budget_instructions_stay_static_across_normal_turns():
    from types import SimpleNamespace
    from erp_web.services.ai_agent_budget import agent_budget_instructions

    def fake_ctx(tool_calls: int, *, limit: int = 240, remaining_seconds: float = 600.0):
        return SimpleNamespace(
            usage=SimpleNamespace(tool_calls=tool_calls),
            deps=SimpleNamespace(
                tool_runtime=SimpleNamespace(max_tool_calls=limit, run_support=object()),
                execution_context=SimpleNamespace(remaining_seconds=lambda: remaining_seconds),
            ),
        )

    normal_0 = agent_budget_instructions(fake_ctx(0))
    normal_1 = agent_budget_instructions(fake_ctx(1))
    normal_50 = agent_budget_instructions(fake_ctx(50))
    assert normal_0 == normal_1 == normal_50
    low = agent_budget_instructions(fake_ctx(230))
    assert low != normal_0 and "临近上限" in low
    exhausted = agent_budget_instructions(fake_ctx(240))
    assert "已耗尽" in exhausted and "已关闭" in exhausted
    ending = agent_budget_instructions(fake_ctx(10, remaining_seconds=90))
    assert ending == normal_0


def test_matching_deprioritizes_already_discovered_tools_and_ranks_name_hits():
    class FakeCtx:
        discovered_tool_names = frozenset({"draft_attributes_read"})

    corpus = [
        ToolDefinition(
            name="draft_attributes_read",
            description="读取草稿和类目属性，先用 draft_read，配合 category_match、draft_pricing_preview、draft_sku_variants_check",
        ),
        ToolDefinition(name="draft_read", description="读取单份草稿详情"),
        ToolDefinition(name="category_match", description="自动匹配平台类目"),
        ToolDefinition(name="copy_generate", description="生成平台文案标题与描述"),
    ]
    ranked = match_tool_queries(
        FakeCtx(),
        ["draft read image preparation", "draft category match", "draft copy title generate"],
        corpus,
    )
    assert ranked[:3] == ["category_match", "copy_generate", "draft_read"] or set(ranked[:3]) == {
        "draft_read", "category_match", "copy_generate",
    }
    assert ranked[-1] == "draft_attributes_read"


@pytest.mark.parametrize("name,raw", [
    ("search_tools", '{"queries":["a"'),
    ("search_tools", '{"queries":["a"],"extra":[]'),
    ("search_tools", '{"queries":["a"]}'),
    ("search_tools", {"queries": ["a"]}),
    ("product_sku_facts_update", '{"queries":["a"]'),
    ("run_code", '{"code":"x"'),
])
def test_search_argument_hook_leaves_other_inputs_untouched(name, raw):
    call = ToolCallPart(name, raw)
    assert close_search_arguments(None, call=call, tool_def=ToolDefinition(name=name), args=raw) is raw


@pytest.mark.parametrize("missing_brace", [False, True])
def test_batch_search_discovers_more_than_three_tools_without_repeating_discovered(tmp_path, missing_brace):
    queries_round_1 = [
        "draft read image preparation",
        "draft images prepare",
        "draft images wait",
        "draft attributes read",
        "draft category match",
        "product publish validate",
        "draft pricing preview",
    ]
    queries_round_2 = [
        "draft_attributes_read",
        "draft changes apply",
        "sku variants check",
        "copy generate title description",
    ]
    requests = []

    async def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        requests.append(names)
        if len(requests) == 1:
            raw = json.dumps({"queries": queries_round_1})
            yield {0: DeltaToolCall(name="search_tools", json_args=raw[:-1] + " " if missing_brace else raw, tool_call_id="s1")}
        elif len(requests) == 2:
            yield {0: DeltaToolCall(name="search_tools", json_args=json.dumps({"queries": queries_round_2}), tool_call_id="s2")}
        else:
            yield "已完成批量工具发现。"

    ui = service(tmp_path, FunctionModel(stream_function=model, profile={"supported_native_tools": frozenset()}),
                 build_global_chat_toolset(get_context()))
    asyncio.run(ui.prepare_run(body("完整准备草稿")).stream(lambda _: None))
    assert len(requests) == 3
    assert {
        "draft_images_prepare", "draft_images_wait", "draft_attributes_read",
        "product_publish_validate", "draft_pricing_preview", "draft_read", "category_match",
    } <= requests[1]
    assert {"draft_changes_apply", "draft_sku_variants_check", "copy_generate"} <= requests[2]


@pytest.mark.parametrize("vision", [False, True])
def test_mixed_sku_and_image_query_discovers_reader_in_full_catalog(tmp_path, vision):
    queries = ["draft sku read", "product image read", "product_sku_facts_update", "draft images"]
    requests = []

    async def model(messages, info):
        requests.append({tool.name: tool.description or "" for tool in info.function_tools})
        if len(requests) == 1:
            yield {0: DeltaToolCall(name="search_tools", json_args=json.dumps({"queries": queries}),
                                    tool_call_id="find-sku-images")}
        else:
            yield "已查找所需工具。"

    capabilities = ["chat", "tool_calling"]
    if vision:
        capabilities.append("image_understanding")
    config = {"ai_models": [{"id": "test", "capabilities": capabilities}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    toolset = build_global_chat_toolset(get_context(), chat_config=config)
    ui = service(tmp_path, FunctionModel(stream_function=model, profile={"supported_native_tools": frozenset()}), toolset)
    asyncio.run(ui.prepare_run(body("把当前草稿 SKU 图片上的尺寸识别写入 SKU 包装尺寸")).stream(lambda _: None))
    assert len(requests) == 2
    # 真实工具目录同时保留直接入口和可选脚本，原生沙箱使用说明仍可见。
    descriptions = requests[1]
    assert ("product_image_read" in descriptions) == vision
    assert "跨脚本复用" not in descriptions["draft_attributes_read"]
    assert "均可直接提交 changes" in descriptions["product_sku_facts_update"]
    assert "优先用同名顶层工具" in descriptions["run_code"]
    assert "Monty" in descriptions["run_code"]


@pytest.mark.parametrize("native_search", [False, True])
def test_full_catalog_starts_small_and_restores_only_discovered_tools(tmp_path, native_search, record_property):
    requests = []
    async def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        requests.append(names)
        if len(requests) == 1:
            assert names <= {"search_tools", "run_code", "request_user_input", "business_data_catalog", "business_data_read"}
            assert sum(len(t.description or "") + len(json.dumps(t.parameters_json_schema)) for t in info.function_tools) < 7000
            # 保留包装证据与净毛重规则；此上限只防止误注入完整工具目录。
            assert len(info.instructions or "") < 16000
            record_property('initial_instruction_chars', len(info.instructions or ''))
            record_property('initial_tool_contract_chars', len(json.dumps([
                {'name': tool.name, 'description': tool.description, 'parameters': tool.parameters_json_schema}
                for tool in info.function_tools], ensure_ascii=False, separators=(',', ':'))))
            record_property('initial_tool_count', len(info.function_tools))
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["product_publish_validate"]}', tool_call_id="find-validate")}
        else:
            assert "product_publish_validate" in names
            assert names <= {"search_tools", "run_code", "request_user_input", "product_publish_validate", "business_data_catalog", "business_data_read"}
            assert "async def product_publish_validate(" in info.instructions
            assert "async def order_detail_read(" not in info.instructions
            yield "已找到预检能力。"
    profile = None if native_search else {"supported_native_tools": frozenset()}
    ui = service(tmp_path, FunctionModel(stream_function=model, profile=profile), build_global_chat_toolset(get_context()))
    for number in (1, 2):
        chunks = []
        asyncio.run(ui.prepare_run(body("查看预检工具", message_id=f"u{number}")).stream(chunks.append))
        assert b'"type":"error"' not in b"".join(chunks)
    assert len(requests) == 3


def test_discovery_does_not_execute_approval_tool_and_resume_does_not_repeat_write(tmp_path):
    executed = []
    async def model(messages, info):
        if "publish" not in {t.name for t in info.function_tools}:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["publish"]}', tool_call_id="find-publish")}
        elif not business_returns(messages):
            assert "async def publish(" not in (info.instructions or "")
            yield {0: DeltaToolCall(name="publish", json_args='{"draft_id":"d1"}', tool_call_id="publish-once")}
        else:
            yield "提交成功。"
    toolset = replace(tools(binding("publish", lambda args, _: executed.append(args) or {"ok": True}, approval=True, write=True)), defer_loading=True)
    ui = service(tmp_path, FunctionModel(stream_function=model, profile={"supported_native_tools": frozenset()}), toolset)
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    assert executed == []
    pending = ui.call_store.pending(CONVERSATION)
    assert pending and len(pending[0].approvals) == 1
    messages = ui.dump_ui_messages(CONVERSATION)["messages"]
    approvals = []
    for message in messages:
        for part in message.get("parts", []):
            if part.get("state") == "approval-requested":
                part["state"] = "approval-responded"
                part["approval"]["approved"] = True
                approvals.append(part)
    request = json.dumps({"id": CONVERSATION, "trigger": "submit-message", "messages": [{"id": "approval", "role": "assistant", "parts": approvals}]}).encode()
    asyncio.run(ui.prepare_run(request, approval_token="test-token").stream(lambda _: None))
    assert executed == [{"draft_id": "d1"}]
    assert ui.call_store.pending(CONVERSATION) is None
    # 动态工具发现注入的 SystemPromptPart 仅发给模型，不作为 system 消息泄露到前端对话流。
    dumped_messages = ui.dump_ui_messages(CONVERSATION)["messages"]
    assert all(msg["role"] != "system" for msg in dumped_messages)
    dumped_text = json.dumps(dumped_messages, ensure_ascii=False)
    assert "New direct-only tools have been discovered" not in dumped_text
    assert "New functions are now available" not in dumped_text
    assert "Use these as top-level tool calls" not in dumped_text


def test_tool_discovery_filters_low_score_description_noise():
    toolset = build_global_chat_toolset(get_context())
    corpus = [
        ToolDefinition(name=binding.definition.name, description=binding.definition.description)
        for binding in toolset.bindings.values()
    ]
    pricing = match_tool_queries(None, ["draft pricing"], corpus)
    assert set(pricing) == {
        "draft_pricing_preview",
        "draft_pricing_preview_batch",
        "draft_bundle_pricing_simulate",
        "draft_bundle_pricing_simulate_batch",
        "draft_pricing_apply",
        "draft_pricing_apply_batch",
    }
    exact_mix = match_tool_queries(
        None,
        ["draft_read", "category_match_batch", "draft pricing preview"],
        corpus,
    )
    assert exact_mix == ["draft_read", "category_match_batch", "draft_pricing_preview"]
    attrs = match_tool_queries(None, ["category attributes query 属性定义"], corpus)
    assert {"category_attributes_query", "category_attribute_values_query"} <= set(attrs)
    assert not ({"online_products_change", "order_fulfillment_read"} & set(attrs))
