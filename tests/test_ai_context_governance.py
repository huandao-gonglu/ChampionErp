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

    # 窗口故意设小到 12,000 tokens，使 40% ClearToolResults 与 60% SummarizingCompaction 均触发。
    compacted = asyncio.run(
        apply_tiered_context_compaction(ctx, req_ctx, msgs, window_tokens=12_000)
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
