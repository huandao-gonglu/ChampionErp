"""原生工具重试必须闭合消息，实际执行额度不得被纠正预留位置放大。"""

import pytest
import asyncio
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel

from erp_web.schemas.ai_tools import AiToolDefinition
from erp_web.services.ai_agent_factory import (
    AiAgentExecutionError,
    AiAgentExecutionProfile,
)
from erp_web.services.ai_tool_registry import AiToolSet, deadline_aware_tool_executor
from tests.test_category_match_agent_service import factory_for


def test_active_model_stream_is_not_stopped_by_the_request_timeout():
    """请求超时交给 Provider，持续产出内容的整轮运行不设墙钟截止时间。"""
    chunks = []
    closed = []

    async def stream(messages, info):
        assert info.model_settings["timeout"] == pytest.approx(0.03)
        try:
            for index in range(6):
                chunks.append(index)
                yield "继续生成"
                await asyncio.sleep(0.02)
        finally:
            closed.append(True)

    factory_for(FunctionModel(stream_function=stream)).run_sync(
        profile=AiAgentExecutionProfile(
            use_case_id="test.budget", output_type=str, toolset_id="test.stream",
            permissions=frozenset(), budget_profile="test.budget", timeout_seconds=0.03,
            max_model_requests=2, max_tool_calls=1, max_tool_output_bytes=4096,
        ),
        instructions="持续返回文本。", user_prompt="完成持续输出。",
        toolset=AiToolSet("test.stream", {}),
    )
    assert chunks == list(range(6))
    assert closed == [True]


def test_focused_agent_domain_deadline_closes_stream_with_deadline_exceeded():
    """显式传入 domain_deadline_seconds 的后台 focused Agent 到达截止后立即中止流并返回 TASK_DEADLINE_EXCEEDED。"""
    closed = []

    async def slow_stream(messages, info):
        try:
            for index in range(10):
                yield f"chunk-{index}"
                await asyncio.sleep(0.05)
        finally:
            closed.append(True)

    with pytest.raises(AiAgentExecutionError) as captured:
        factory_for(FunctionModel(stream_function=slow_stream)).run_sync(
            profile=AiAgentExecutionProfile(
                use_case_id="test.focused", output_type=str, toolset_id="test.deadline",
                permissions=frozenset(), budget_profile="test.focused", timeout_seconds=5,
                max_model_requests=2, max_tool_calls=1, max_tool_output_bytes=4096,
            ),
            instructions="持续返回文本。", user_prompt="测试领域截止。",
            toolset=AiToolSet("test.deadline", {}),
            domain_deadline_seconds=0.04,
        )
    assert captured.value.code == "TASK_DEADLINE_EXCEEDED"
    assert captured.value.retryable is True
    assert closed == [True]


def run_model(model, executions):
    definition = AiToolDefinition(
        name="lookup",
        version="1",
        description="只读查询",
        required_permission="test.read",
        input_schema={
            "type": "object",
            "required": ["value"],
            "properties": {"value": {"type": "string"}},
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "required": ["value"],
            "properties": {"value": {"type": "string"}},
            "additionalProperties": False,
        },
    )

    def execute(arguments, context):
        context.bounded_timeout_seconds()
        executions.append(arguments["value"])
        return arguments

    toolset = AiToolSet.bind(
        "test.lookup", (definition,), {"lookup": deadline_aware_tool_executor(execute)}
    )
    return factory_for(FunctionModel(model)).run_sync(
        profile=AiAgentExecutionProfile(
            use_case_id="test.budget",
            output_type=str,
            toolset_id=toolset.toolset_id,
            permissions=frozenset({"test.read"}),
            budget_profile="test.budget",
            timeout_seconds=10,
            max_model_requests=6,
            max_tool_calls=4,
            max_tool_output_bytes=4096,
        ),
        instructions="查询后回答。",
        user_prompt="测试通用工具预算。",
        toolset=toolset,
    )


def test_depleted_budget_rejects_hidden_extra_call():
    executions = []
    turns = 0

    def model(messages, info):
        nonlocal turns
        turns += 1
        if turns == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("lookup", {"value": str(i)}, tool_call_id=f"read-{i}")
                    for i in range(4)
                ]
            )
        assert not info.function_tools
        if turns == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "lookup", {"value": ["格式错误"]}, tool_call_id="fifth"
                    )
                ]
            )
        assert any(
            isinstance(part, RetryPromptPart) and part.tool_call_id == "fifth"
            for message in messages
            for part in message.parts
        )
        return ModelResponse(parts=[TextPart("已根据已有结果完成。")])

    with pytest.raises(AiAgentExecutionError) as captured:
        run_model(model, executions)
    assert captured.value.code == "AI_AGENT_USAGE_LIMIT_EXCEEDED"
    assert sorted(executions) == ["0", "1", "2", "3"]


def test_oversized_batch_is_stopped_by_native_hard_limit_before_any_execution():
    executions = []

    def model(messages, info):
        return ModelResponse(
            parts=[
                ToolCallPart("lookup", {"value": str(i)}, tool_call_id=f"read-{i}")
                for i in range(6)
            ]
        )

    with pytest.raises(AiAgentExecutionError) as captured:
        run_model(model, executions)
    assert executions == []
    assert captured.value.code == "AI_AGENT_USAGE_LIMIT_EXCEEDED"
    assert captured.value.details["origin"] == "local"
