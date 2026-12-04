"""长批量任务上下文治理回归：诊断面板、阶段边界收口、Harness 分层压缩、批量工具常驻与标签拦截。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage

from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.facades.agent_tool_visibility import BATCH_DRAFT_TOOLS
from erp_web.services.ai_context_compaction import (
    apply_tiered_context_compaction,
    compact_completed_stages,
)
from erp_web.services.ai_context_diagnostics import (
    build_context_diagnostics,
    clear_compaction_events,
    get_compaction_events,
)
from erp_web.services.chat_reply_text import (
    has_unclosed_think,
    is_internal_summary_markup,
    visible_reply,
)
from tests.test_draft_edit_capabilities import seed_draft
from tests.test_native_agent_integration import CONVERSATION, body, service


def _make_stage_history() -> list:
    """构造覆盖 类目 → 文案 → 属性 → 核价 的多阶段对话历史（含大思考和大脚本结果）。"""
    big_thinking = "A" * 8000
    big_return = {"output": "X" * 8000}
    return [
        ModelRequest(parts=[UserPromptPart(content="把选中的 20 个草稿做了 除开图片")], instructions="S" * 1000),
        ModelResponse(
            parts=[
                ThinkingPart(content=big_thinking),
                ToolCallPart(tool_name="run_code", args={"code": "await category_match_batch(...)"}, tool_call_id="c1"),
            ],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=40_000, output_tokens=500, cache_read_tokens=30_000),
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="run_code",
                    content=big_return,
                    tool_call_id="c1",
                    metadata={
                        "code_mode": True,
                        "tool_calls": {},
                        "tool_returns": {
                            "c1__0": {
                                "tool_name": "category_match_batch",
                                "tool_call_id": "c1__0",
                                "content": {
                                    "items": [
                                        {"draft_id": "d1", "status": "matched", "updated_at": "2026-11-29T01:00:00Z"},
                                        {"draft_id": "d2", "status": "forbidden"},
                                    ]
                                },
                            }
                        },
                    },
                )
            ]
        ),
        ModelResponse(
            parts=[
                ThinkingPart(content=big_thinking),
                ToolCallPart(tool_name="run_code", args={"code": "await copy_generate_batch(...)"}, tool_call_id="c2"),
            ],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=70_000, output_tokens=500, cache_read_tokens=65_000),
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="run_code",
                    content={"output": "copy ok"},
                    tool_call_id="c2",
                    metadata={
                        "code_mode": True,
                        "tool_calls": {},
                        "tool_returns": {
                            "c2__0": {
                                "tool_name": "copy_generate_batch",
                                "tool_call_id": "c2__0",
                                "content": {
                                    "items": [{"draft_id": "d1", "ok": True, "updated_at": "2026-11-29T01:05:00Z"}]
                                },
                            }
                        },
                    },
                )
            ]
        ),
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="draft_pricing_preview_batch", args={"draft_ids": ["d1"]}, tool_call_id="c3"),
            ],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=110_000, output_tokens=300, cache_read_tokens=105_000),
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="draft_pricing_preview_batch",
                    content={"items": [{"draft_id": "d1", "ok": True, "preview_id": "p1"}]},
                    tool_call_id="c3",
                )
            ]
        ),
        ModelResponse(
            parts=[TextPart(content="核价预览已完成，准备应用售价。")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=112_000, output_tokens=100, cache_read_tokens=110_000),
        ),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]


def test_stage_boundary_closure_compacts_completed_stages_and_preserves_user_and_audit():
    clear_compaction_events("conv_stage_test")
    history = _make_stage_history()
    snapshot = list(history)
    support = SimpleNamespace()

    compacted, changed = compact_completed_stages(
        history,
        conversation_id="conv_stage_test",
        support=support,
        min_chars=4_000,
    )
    assert changed is True
    # 原生历史绝不被原地修改。
    assert history == snapshot
    assert len(compacted) < len(history)
    # 保留用户原话，且生成包含禁售与成功回执的阶段收口摘要。
    all_user_texts = [
        p.content for m in compacted if isinstance(m, ModelRequest)
        for p in m.parts if isinstance(p, UserPromptPart)
    ]
    assert "把选中的 20 个草稿做了 除开图片" in all_user_texts
    assert "继续" in all_user_texts
    summary_parts = [
        p.content for m in compacted if isinstance(m, ModelRequest)
        for p in m.parts if isinstance(p, SystemPromptPart) and "阶段边界收口回执" in str(p.content)
    ]
    assert len(summary_parts) == 1
    assert "d1" in summary_parts[0]
    assert "d2" in summary_parts[0]
    assert "draft_attributes_read_batch" in summary_parts[0]
    # 再次调用命中缓存，不重复记录压缩事件。
    compacted_again, changed_again = compact_completed_stages(
        history,
        conversation_id="conv_stage_test",
        support=support,
        min_chars=4_000,
    )
    assert changed_again is True
    assert compacted_again == compacted
    events = get_compaction_events("conv_stage_test")
    assert len(events) == 1
    assert events[0]["tier"] == "阶段边界收口"
    assert events[0]["reclaimed_tokens"] > 0


def test_tiered_compaction_triggers_clear_and_summarizing_and_warns_near_limit():
    clear_compaction_events("conv_tier_test")
    msgs = [
        ModelRequest(parts=[UserPromptPart(content="批量处理草稿")]),
        *[
            msg
            for i in range(6)
            for msg in (
                ModelResponse(
                    parts=[ToolCallPart(tool_name="run_code", args={"code": f"step({i})"}, tool_call_id=f"call_{i}")],
                    model_name="test-model",
                ),
                ModelRequest(
                    parts=[ToolReturnPart(tool_name="run_code", content={"output": f"payload-{i}-" + ("Z" * 8000)}, tool_call_id=f"call_{i}")]
                ),
            )
        ],
        ModelResponse(parts=[TextPart(content="处理中")], model_name="test-model"),
        ModelRequest(parts=[UserPromptPart(content="继续处理")]),
    ]
    support = SimpleNamespace()
    ctx = SimpleNamespace(
        model=TestModel(),
        deps=SimpleNamespace(
            execution_context=SimpleNamespace(business_scope={"conversation_id": "conv_tier_test"}),
            tool_runtime=SimpleNamespace(run_support=support),
        ),
    )
    req_ctx = ModelRequestContext(model=TestModel(), messages=msgs, model_settings=None, model_request_parameters=SimpleNamespace(function_tools=[], output_tools=[], builtin_tools=[]))

    # 窗口故意设小到 8,000 tokens，使 65% ClearToolResults 与 78% SummarizingCompaction 均触发。
    compacted = asyncio.run(
        apply_tiered_context_compaction(ctx, req_ctx, msgs, window_tokens=8_000)
    )
    assert len(compacted) < len(msgs)
    events = get_compaction_events("conv_tier_test")
    assert any(e["strategy"] == "ClearToolResults" for e in events)
    assert any(e["strategy"] == "SummarizingCompaction" for e in events)


def test_context_diagnostics_projects_breakdown_timeline_and_compactions():
    clear_compaction_events("conv_diag_test")
    history = _make_stage_history()
    compact_completed_stages(history, conversation_id="conv_diag_test", min_chars=4_000)
    diag = build_context_diagnostics("conv_diag_test", history)
    assert diag["ok"] is True
    assert diag["summary"]["request_count"] == 4
    assert diag["summary"]["latest_input_tokens"] == 112_000
    assert diag["summary"]["compaction_count"] == 1
    assert diag["summary"]["overall_cache_hit_rate"] > 0.9
    keys = {item["key"] for item in diag["breakdown"]}
    assert {"thinking", "tool_return:run_code", "system_instructions"} <= keys
    assert len(diag["timeline"]) == 4


def test_multi_draft_selection_pre_discloses_batch_draft_tools_without_search(tmp_path):
    """多草稿批量场景首轮即常驻批量工具，避免长上下文中途 search_tools 击穿前缀缓存。"""
    app, d1 = seed_draft()
    _, d2 = seed_draft()
    seen_tools: list[set[str]] = []

    async def model(messages, info):
        seen_tools.append({tool.name for tool in info.function_tools})
        yield "批量工具已就绪。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(
        ui.prepare_run(body("批量处理选中草稿", page_context={"page": "drafts", "selected_draft_ids": [d1, d2]})).stream(lambda _: None)
    )
    assert len(seen_tools) == 1
    assert BATCH_DRAFT_TOOLS <= seen_tools[0]


def test_single_draft_batch_call_does_not_expand_all_batch_tools_while_multi_draft_stays_monotonic(tmp_path):
    """单草稿调用单个 *_batch 工具不得中途展开其余 BATCH_DRAFT_TOOLS 击穿前缀缓存；多草稿续跑仍单调保持可见。"""
    from pydantic_ai.tools import ToolDefinition
    from erp_web.facades.agent_tool_visibility import prepare_chat_tools

    app, d1 = seed_draft()
    _, d2 = seed_draft()
    prepare = prepare_chat_tools(app.products)
    all_defs = [
        ToolDefinition(name=name, description=name, defer_loading=True)
        for name in (*BATCH_DRAFT_TOOLS, "business_data_catalog", "business_data_read", "draft_read")
    ]

    # 1) 单草稿仅调用了 category_match_batch([d1])，不应顺带把其余 *_batch 工具全部 defer_loading=False。
    single_support = SimpleNamespace(page_context={"page": "drafts", "selected_draft_ids": [d1]}, target_draft_ids=())
    single_ctx = SimpleNamespace(
        run_id="r_single",
        run_step=1,
        messages=[
            ModelRequest(
                parts=[UserPromptPart(content="处理选中的草稿")],
                metadata={"page_context": {"page": "drafts", "selected_draft_ids": [d1]}},
            ),
            ModelResponse(
                parts=[ToolCallPart(tool_name="category_match_batch", args={"draft_ids": [d1]}, tool_call_id="c1")]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="category_match_batch",
                        content={"total": 1, "items": [{"draft_id": d1, "ok": True}]},
                        tool_call_id="c1",
                    )
                ]
            ),
        ],
        deps=SimpleNamespace(
            permissions=frozenset({"product.read", "draft.read"}),
            tool_runtime=SimpleNamespace(run_support=single_support),
        ),
    )
    single_out = asyncio.run(prepare(single_ctx, all_defs))
    single_disclosed = {t.name for t in single_out if not t.defer_loading}
    assert "draft_pricing_preview_batch" not in single_disclosed
    assert "product_publish_validate_batch" not in single_disclosed

    # 2) 多草稿场景在用户回答 request_user_input（新消息 page_context=None）后仍保持 BATCH_DRAFT_TOOLS 可见。
    multi_support = SimpleNamespace(page_context=None, target_draft_ids=())
    multi_ctx = SimpleNamespace(
        run_id="r_multi",
        run_step=2,
        messages=[
            ModelRequest(
                parts=[UserPromptPart(content="处理选中的草稿")],
                metadata={"page_context": {"page": "drafts", "selected_draft_ids": [d1, d2]}},
            ),
            ModelRequest(parts=[UserPromptPart(content="保修期填 30 天")], metadata={"page_context": None}),
        ],
        deps=SimpleNamespace(
            permissions=frozenset({"product.read", "draft.read"}),
            tool_runtime=SimpleNamespace(run_support=multi_support),
        ),
    )
    multi_out = asyncio.run(prepare(multi_ctx, all_defs))
    multi_disclosed = {t.name for t in multi_out if not t.defer_loading}
    assert BATCH_DRAFT_TOOLS <= multi_disclosed


def test_reply_guard_rejects_analysis_summary_and_thinking_tags(tmp_path):
    """模型输出 <analysis>...</analysis><summary>...</summary> 或未闭合 <thinking> 时触发原生 ModelRetry 并恢复中文结论。"""
    assert is_internal_summary_markup("<analysis>\nLet me analyze...\n</analysis>\n<summary>Done</summary>")
    assert has_unclosed_think("<thinking>Now remaining 65 SKUs...")
    assert visible_reply("<thinking>内部推理</thinking>\n这是面向用户的中文结论。") == "这是面向用户的中文结论。"

    app, draft_id = seed_draft()
    attempts = 0

    async def model(messages, info):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            yield "<analysis>\nLet me chronologically analyze this conversation.\n</analysis>\n<summary>Done</summary>"
        else:
            yield "已完成 21 份草稿准备，排除 2 份禁售草稿。"

    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    chunks = []
    asyncio.run(ui.prepare_run(body("汇总结果", target_draft_ids=[draft_id])).stream(chunks.append))
    assert attempts == 2
    dumped = ui.dump_ui_messages(CONVERSATION)
    final_texts = [
        p["text"]
        for m in dumped["messages"]
        if m["role"] == "assistant"
        for p in m["parts"]
        if p.get("type") == "text"
    ]
    assert any("已完成 21 份草稿准备" in text for text in final_texts)
    assert not any("<analysis>" in text for text in final_texts)


def test_stage_closure_gates_on_watermark_protects_active_reads_and_keeps_lossless_receipts():
    """回归：低水位不提前打断缓存；只读变体检查不推进阶段；属性阶段不抹掉属性定义与 SKU 事实；全部失败/禁售/缺失项无损保留。"""
    clear_compaction_events("conv_reg_test")
    selected_ids = [f"d{i:02d}" for i in range(1, 24)]
    cat_items = (
        [{"draft_id": f"d{i:02d}", "ok": True, "status": "matched", "updated_at": f"2026-11-29T06:18:0{i}Z"} for i in range(1, 7)]
        + [{"draft_id": "d07", "ok": False, "status": "forbidden", "error_code": "CATEGORY_FORBIDDEN_NO_ALTERNATIVE"}]
        + [{"draft_id": f"d{i:02d}", "ok": False, "status": "failed", "error_code": "AI_PROVIDER_API_ERROR"} for i in range(8, 12)]
        + [{"draft_id": "d12", "ok": False, "status": "failed", "error_code": "UnexpectedModelBehavior"}]
        + [{"draft_id": f"d{i:02d}", "ok": False, "status": "failed", "error_code": "CATEGORY_SERVICE_UNAVAILABLE"} for i in range(13, 23)]
    )
    read_common_items = [
        {"draft_id": f"d{i:02d}", "ok": True, "result": {"product": {"name": f"测试商品{i:02d}"}}}
        for i in range(1, 23)
    ] + [
        {"draft_id": "d23_typo", "ok": False, "error_code": "DRAFT_NOT_FOUND", "error": "草稿不存在"}
    ]
    base_history = [
        ModelRequest(
            parts=[UserPromptPart(content="处理选中的草稿 除开图片")],
            metadata={"page_context": {"page": "drafts", "selected_draft_ids": selected_ids}},
            instructions="I" * 2000,
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_attributes_read_batch", args={"draft_ids": selected_ids, "scope": "common"}, tool_call_id="rc1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=30_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_attributes_read_batch", content={"items": read_common_items, "pad": "P" * 10000}, tool_call_id="rc1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="category_match_batch", args={"draft_ids": selected_ids[:22]}, tool_call_id="cm1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=42_000, output_tokens=400),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="category_match_batch", content={"items": cat_items, "pad": "C" * 8000}, tool_call_id="cm1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_attributes_read_batch", args={"draft_ids": selected_ids[:6], "scope": "sku"}, tool_call_id="rs1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=48_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_attributes_read_batch", content={"items": [{"draft_id": "d01", "ok": True}], "sku_blob": "S" * 12000}, tool_call_id="rs1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="category_attributes_query_batch", args={"category_ids": ["90463"]}, tool_call_id="qa1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=55_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="category_attributes_query_batch", content={"items": [{"category_id": "90463"}], "schema_blob": "Q" * 15000}, tool_call_id="qa1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_sku_variants_check_batch", args={"draft_ids": selected_ids[:6]}, tool_call_id="vc1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=65_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_sku_variants_check_batch", content={"items": [{"draft_id": "d01", "ok": True}]}, tool_call_id="vc1")]
        ),
    ]

    # 1. 只读 draft_sku_variants_check_batch 不得把最高阶段推进到 attributes，因此此时不收口。
    _, changed_on_variants = compact_completed_stages(base_history, conversation_id="conv_reg_test", min_chars=4_000)
    assert changed_on_variants is False

    # 追加文案与属性写入（模拟真实乱序：先查属性表，再写文案，再写属性）。
    attrs_history = [
        *base_history,
        ModelResponse(
            parts=[ToolCallPart(tool_name="copy_generate_batch", args={"draft_ids": selected_ids[:6]}, tool_call_id="cp1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=68_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="copy_generate_batch", content={"items": [{"draft_id": "d01", "ok": True}]}, tool_call_id="cp1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_changes_apply", args={"draft_id": "d01"}, tool_call_id="da1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=70_800, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_changes_apply", content={"draft_id": "d01", "ok": False, "error": {"code": "ATTRIBUTE_VALUE_INVALID"}}, tool_call_id="da1")]
        ),
        ModelResponse(parts=[TextPart(content="正在修正属性")], model_name="deepseek-flash"),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]

    # 2. 低水位（70.8K < 76K = 38% of 200K）时不触发阶段收口，保住前缀缓存。
    _, changed_low_water = compact_completed_stages(
        attrs_history,
        conversation_id="conv_reg_test",
        min_chars=4_000,
        min_total_tokens=76_000,
    )
    assert changed_low_water is False

    # 3. 达到水位时（min_total_tokens=60_000），在 attributes 阶段只收口 category，严禁删掉后续的 SKU 读取与类目属性定义表！
    support = SimpleNamespace()
    compacted_attrs, changed_attrs = compact_completed_stages(
        attrs_history,
        conversation_id="conv_reg_test",
        support=support,
        min_chars=4_000,
        min_total_tokens=60_000,
    )
    assert changed_attrs is True
    kept_tool_returns = [
        p.tool_name
        for m in compacted_attrs
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]
    assert "draft_attributes_read_batch" in kept_tool_returns
    assert "category_attributes_query_batch" in kept_tool_returns
    assert "category_match_batch" not in kept_tool_returns

    # 4. 收口回执必须无损保留全部 15 个失败草稿 ID、禁售项商品名以及 DRAFT_NOT_FOUND 缺失项。
    receipt_text = next(
        p.content
        for m in compacted_attrs
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, SystemPromptPart) and "阶段边界收口回执" in str(p.content)
    )
    assert "d07(测试商品07)" in receipt_text
    assert "d23_typo:DRAFT_NOT_FOUND" in receipt_text
    for idx in range(8, 23):
        assert f"d{idx:02d}" in receipt_text
    assert "不得只汇报成功子集" in receipt_text

    # 5. 进入 pricing 阶段且再次超过水位后，属性定义表与 SKU 读取才允许一并收口。
    pricing_history = [
        *attrs_history[:-2],
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_pricing_preview_batch", args={"draft_ids": selected_ids[:6]}, tool_call_id="pr1")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=85_000, output_tokens=300),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_pricing_preview_batch", content={"items": [{"draft_id": "d01", "ok": True}]}, tool_call_id="pr1")]
        ),
        ModelResponse(parts=[TextPart(content="准备应用核价")], model_name="deepseek-flash"),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]
    compacted_pricing, changed_pricing = compact_completed_stages(
        pricing_history,
        conversation_id="conv_reg_test",
        support=support,
        min_chars=4_000,
        min_total_tokens=60_000,
    )
    assert changed_pricing is True
    kept_after_pricing = [
        p.tool_name
        for m in compacted_pricing
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]
    assert "category_attributes_query_batch" not in kept_after_pricing
    assert "draft_pricing_preview_batch" in kept_after_pricing


def test_ai_agent_factory_classifies_provider_sdk_api_error_as_retryable():
    """回归：流式阶段抛出的 openai.APIError 应识别为 AI_PROVIDER_API_ERROR (retryable=True) 而非笼统 AI_AGENT_RUN_FAILED。"""
    from erp_web.services.ai_agent_factory import _safe_agent_error

    FakeOpenAiApiError = type("APIError", (Exception,), {"__module__": "openai._exceptions"})
    err = _safe_agent_error(
        FakeOpenAiApiError("upstream stream interrupted"),
        validator=None,
        conversation_id="conv_err_test",
        task_run_id="run_1",
        use_case_id="category.product_match",
        model_id="deepseek-flash",
        model_name="deepseek-flash",
    )
    assert err.code == "AI_PROVIDER_API_ERROR"
    assert err.retryable is True
    assert "APIError" in str(err)
    assert "upstream stream interrupted" in str(err)


def test_tier1_clear_tool_results_is_monotonic_and_protects_active_prep_reads():
    """回归：Tier 1 清理旧回执后，下一轮即使 Provider 锚点变低也不得回弹到未压缩原文（杜绝 60K↔179K 锯齿乒乓），且 78% 以下保护活跃属性定义表。"""
    from erp_web.services.chat_reply_text import is_tool_call_text

    # 同步回归：<final><parameter name="code">...</parameter></result> 过程标签拦截。
    leaked_final = '<final>\n<parameter name="code">Check findings:\n- ok\n</parameter>\n</result>'
    assert is_tool_call_text(leaked_final) is True
    assert visible_reply(leaked_final) == ""

    clear_compaction_events("conv_pingpong_test")
    big_common = {"items": [{"draft_id": "d1", "blob": "A" * 56_000}]}
    big_schema = {"items": [{"category_id": "90463", "attrs": "B" * 56_000}]}
    msgs = [
        ModelRequest(parts=[UserPromptPart(content="处理勾选的 20 个草稿 除开图片")]),
        # 旧的非准备大回执（可被 Tier 1 清理，净回收 > 200K*6%=12K）
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_attributes_read_batch", args={"draft_ids": ["d1"], "scope": "common"}, tool_call_id="c_common")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=30_000, output_tokens=200),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_attributes_read_batch", content=big_common, tool_call_id="c_common")]
        ),
        # 活跃属性阶段依赖的 category_attributes_query_batch（78% 以下必须保护）
        ModelResponse(
            parts=[ToolCallPart(tool_name="category_attributes_query_batch", args={"category_ids": ["90463"]}, tool_call_id="c_schema")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=45_000, output_tokens=200),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="category_attributes_query_batch", content=big_schema, tool_call_id="c_schema")]
        ),
        # 后续若干 run_code 轮次，将 c_common 和 c_schema 推到 keep_pairs=3 之外
        *[
            msg
            for i in range(5)
            for msg in (
                ModelResponse(
                    parts=[ToolCallPart(tool_name="run_code", args={"code": f"step({i})"}, tool_call_id=f"c_run_{i}")],
                    model_name="deepseek-flash",
                    usage=RequestUsage(input_tokens=136_000 if i == 4 else 55_000, output_tokens=200),
                ),
                ModelRequest(
                    parts=[ToolReturnPart(tool_name="run_code", content={"out": f"r{i}-" + ("X" * 1200)}, tool_call_id=f"c_run_{i}")]
                ),
            )
        ],
        ModelResponse(
            parts=[TextPart(content="继续属性写入")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=136_000, output_tokens=100),
        ),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]

    support = SimpleNamespace()
    ctx = SimpleNamespace(
        model=TestModel(),
        deps=SimpleNamespace(
            execution_context=SimpleNamespace(business_scope={"conversation_id": "conv_pingpong_test"}),
            tool_runtime=SimpleNamespace(run_support=support),
        ),
    )
    req_params = SimpleNamespace(function_tools=[], output_tools=[], builtin_tools=[])
    req_ctx = ModelRequestContext(model=TestModel(), messages=msgs, model_settings=None, model_request_parameters=req_params)

    # 第 1 轮：水位 136K / 200K = 68%（在 65%~78% 之间），应清理 c_common 但保护活跃的 c_schema！
    turn1 = asyncio.run(apply_tiered_context_compaction(ctx, req_ctx, msgs, window_tokens=200_000))
    turn1_returns = {
        p.tool_call_id: p.content
        for m in turn1
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert isinstance(turn1_returns["c_common"], str) and "旧工具结果已省略" in turn1_returns["c_common"]
    assert isinstance(turn1_returns["c_schema"], dict)  # 78% 以下活跃类目属性表受保护，不被误删
    assert "c_common" in support._cleared_tool_call_ids

    # 第 2 轮（关键回归）：Provider 对压缩后的第 1 轮返回较低的 input_tokens=80,000（< 65%=130,000），
    # 持久化历史依然持有未压缩的 c_common，但单调锁必须继续保持 c_common 为已清理态，绝不乒乓回弹！
    msgs_turn2 = [
        *msgs,
        ModelResponse(
            parts=[ToolCallPart(tool_name="run_code", args={"code": "step(5)"}, tool_call_id="c_run_5")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=80_000, output_tokens=150),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="run_code", content={"out": "ok"}, tool_call_id="c_run_5")]
        ),
    ]
    req_ctx2 = ModelRequestContext(model=TestModel(), messages=msgs_turn2, model_settings=None, model_request_parameters=req_params)
    turn2 = asyncio.run(apply_tiered_context_compaction(ctx, req_ctx2, msgs_turn2, window_tokens=200_000))
    turn2_returns = {
        p.tool_call_id: p.content
        for m in turn2
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert isinstance(turn2_returns["c_common"], str) and "旧工具结果已省略" in turn2_returns["c_common"]
    assert len(get_compaction_events("conv_pingpong_test")) == 1

    # 第 3 轮：当水位达到 78% 以上（160K / 200K = 80%）时，允许 Tier 1 放开清理旧的 c_schema 并单调锁住。
    msgs_turn3 = [
        *msgs_turn2,
        ModelResponse(
            parts=[ToolCallPart(tool_name="run_code", args={"code": "step(6)"}, tool_call_id="c_run_6")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=160_000, output_tokens=150),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="run_code", content={"out": "ok"}, tool_call_id="c_run_6")]
        ),
    ]
    req_ctx3 = ModelRequestContext(model=TestModel(), messages=msgs_turn3, model_settings=None, model_request_parameters=req_params)
    turn3 = asyncio.run(apply_tiered_context_compaction(ctx, req_ctx3, msgs_turn3, window_tokens=200_000))
    turn3_returns = {
        p.tool_call_id: p.content
        for m in turn3
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert isinstance(turn3_returns["c_schema"], str) and "旧工具结果已省略" in turn3_returns["c_schema"]
    assert "c_schema" in support._cleared_tool_call_ids


def test_compaction_cache_roi_guard_skips_tiny_reclaim_on_large_window():
    """回归：200K 大窗下若清理旧回执仅省 2K token（< 6% = 12K），宁可保留原样也绝不击穿大前缀 KV 缓存；90% 紧急水位才放宽。"""
    clear_compaction_events("conv_roi_test")
    small_old = {"items": [{"draft_id": "d1", "blob": "A" * 8_000}]}
    msgs = [
        ModelRequest(parts=[UserPromptPart(content="处理勾选草稿")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="draft_attributes_read_batch", args={"draft_ids": ["d1"], "scope": "common"}, tool_call_id="c_small")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=30_000, output_tokens=100),
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="draft_attributes_read_batch", content=small_old, tool_call_id="c_small")]
        ),
        *[
            msg
            for i in range(4)
            for msg in (
                ModelResponse(
                    parts=[ToolCallPart(tool_name="run_code", args={"code": f"step({i})"}, tool_call_id=f"c_r_{i}")],
                    model_name="deepseek-flash",
                    usage=RequestUsage(input_tokens=138_000 if i == 3 else 70_000, output_tokens=100),
                ),
                ModelRequest(
                    parts=[ToolReturnPart(tool_name="run_code", content={"out": f"ok-{i}"}, tool_call_id=f"c_r_{i}")]
                ),
            )
        ],
        ModelResponse(
            parts=[TextPart(content="继续")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=138_000, output_tokens=80),
        ),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]
    support = SimpleNamespace()
    ctx = SimpleNamespace(
        model=TestModel(),
        deps=SimpleNamespace(
            execution_context=SimpleNamespace(business_scope={"conversation_id": "conv_roi_test"}),
            tool_runtime=SimpleNamespace(run_support=support),
        ),
    )
    req_params = SimpleNamespace(function_tools=[], output_tools=[], builtin_tools=[])
    req_ctx = ModelRequestContext(model=TestModel(), messages=msgs, model_settings=None, model_request_parameters=req_params)

    # 常规高水位（138K / 200K = 69%）：净回收仅 ~2K < 12K，必须跳过清理以保住前缀缓存。
    kept = asyncio.run(apply_tiered_context_compaction(ctx, req_ctx, msgs, window_tokens=200_000))
    kept_returns = {
        p.tool_call_id: p.content
        for m in kept
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert isinstance(kept_returns["c_small"], dict)
    assert get_compaction_events("conv_roi_test") == []

    # 紧急满窗水位（184K / 200K = 92% >= 90%）：放宽回收下限至 1,500 token，允许清理并追加 90% 收尾提醒。
    msgs_emergency = [
        *msgs[:-2],
        ModelResponse(
            parts=[TextPart(content="临近满窗")],
            model_name="deepseek-flash",
            usage=RequestUsage(input_tokens=184_000, output_tokens=80),
        ),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
    ]
    req_ctx_em = ModelRequestContext(model=TestModel(), messages=msgs_emergency, model_settings=None, model_request_parameters=req_params)
    emergency_out = asyncio.run(apply_tiered_context_compaction(ctx, req_ctx_em, msgs_emergency, window_tokens=200_000))
    em_returns = {
        p.tool_call_id: p.content
        for m in emergency_out
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert isinstance(em_returns["c_small"], str) and "旧工具结果已省略" in em_returns["c_small"]
    assert any(
        isinstance(p, UserPromptPart) and "90%" in str(p.content)
        for p in emergency_out[-1].parts
    )
