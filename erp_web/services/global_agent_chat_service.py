"""主对话和草稿批量入口共用的原生 Agent service。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from collections.abc import Callable

from pydantic_ai import DeferredToolRequests, ModelRetry, RunContext
from erp_web.services.ai_agent_dependencies import AiAgentDependencies
from erp_web.services.chat_reply_text import (
    has_unclosed_think,
    is_internal_summary_markup,
    is_tool_call_text,
    visible_reply,
)
from erp_web.ai_capability_composition import GLOBAL_CHAT_TOOL_NAMES, application_capability_permissions
from erp_web.services.ai_agent_factory import AiAgentExecutionProfile, AiAgentFactory
from erp_web.services.agent_run_storage import AgentRunStorage
from erp_web.services.agent_instructions import load_instruction_sections
from erp_web.services.chat_images import chat_image_reason
from erp_web.services.user_agents import load_user_agent_instructions
from erp_web.services.online_product_completion import validate_online_completion
from erp_web.stores.agent_call_store import AgentCallStore
from erp_web.schemas.ai_approval import AiToolApprovalMode, normalize_ai_tool_approval_mode

GLOBAL_CHAT_USE_CASE_ID = GLOBAL_CHAT_PROFILE_ID = GLOBAL_CHAT_TOOLSET_ID = (
    "global.chat"
)
GLOBAL_CHAT_CONVERSATION_PREFIX = "conversation_global_chat_"
GLOBAL_CHAT_ACTOR_ID = "local-user"
GLOBAL_CHAT_TENANT_ID = "local"
GLOBAL_CHAT_PROFILE = AiAgentExecutionProfile(
    use_case_id=GLOBAL_CHAT_USE_CASE_ID,
    output_type=str | DeferredToolRequests,
    toolset_id=GLOBAL_CHAT_TOOLSET_ID,
    budget_profile="global.chat.default",
    permissions=application_capability_permissions(),
    timeout_seconds=300,
    max_model_requests=80,
    max_tool_calls=240,
    max_tool_output_bytes=256 * 1024,
    retries=3,
    result_version="global_chat.v2",
    allow_write=True,
    python_tools=True,
    python_retries=4,
    user_input_tool=True,
)

def _is_user_input_only_deferred(requests: DeferredToolRequests) -> bool:
    """仅等待用户回答 request_user_input 时，用户回复开启新的人类交互回合，不沿用上一回合额度残余。"""
    return (
        not requests.approvals
        and bool(requests.calls)
        and all(call.tool_name == "request_user_input" for call in requests.calls)
    )


_LAST_CHANCE_SUMMARY_PROMPT = (
    "这是最后一次回复机会：严禁输出任何工具调用标记（如 <｜DSML｜...>）或 <think>/<thinking>/<analysis>/<summary> 标签，也不要继续调用工具。"
    "请直接用清晰中文正文，基于已有回执汇总已完成、跳过、失败及需要用户补充确认的清单，不要重放已完成的写操作。"
)


def validate_chat_output(ctx: RunContext[AiAgentDependencies], output: Any):
    if isinstance(output, str):
        last_chance = ctx.max_retries > 0 and ctx.retry + 1 >= ctx.max_retries
        if is_tool_call_text(output):
            if last_chance:
                raise ModelRetry(_LAST_CHANCE_SUMMARY_PROMPT)
            raise ModelRetry("刚才返回的是工具调用标记，未执行。已有回执足以回答时，请直接给用户结论；"
                             "仍缺数据时通过原生工具调用补查，不要重放已完成的操作。")
        if is_internal_summary_markup(output):
            if last_chance:
                raise ModelRetry(_LAST_CHANCE_SUMMARY_PROMPT)
            raise ModelRetry("刚才返回的是内部摘要/分析标签（<analysis>/<summary>），不是面向用户的回复。"
                             "请不要输出这些标签：如仍有未完成的收尾步骤请通过原生工具推进，"
                             "否则直接用清晰中文正文汇总已完成、跳过、失败及待确认清单，不要重放已完成的写操作。")
        if has_unclosed_think(output) or (output.strip() and not visible_reply(output)):
            if last_chance:
                raise ModelRetry(_LAST_CHANCE_SUMMARY_PROMPT)
            raise ModelRetry("刚才的回复包含未闭合的 <think>/<thinking> 标签或缺少可见正文，用户无法看到答复。"
                             "请不要在正文中输出 <think>/<thinking> 标签：如任务未完成请继续通过原生工具调用推进，"
                             "否则直接用清晰中文正文给出结论，不要重放已完成的写操作。")
    return validate_online_completion(ctx, output)


class GlobalAgentChatService:
    def __init__(
        self,
        *,
        app_dir: Path | str,
        app_config: dict | None,
        message_store: Any,
        toolset: Any,
        factory: Any = None,
        call_store: AgentCallStore | None = None,
        title_scheduler: Callable | None = None,
        approval_mode_reader: Callable[[], AiToolApprovalMode] | None = None,
    ) -> None:
        self.title_scheduler = title_scheduler
        self.app_dir = Path(app_dir)
        self.app_config = dict(app_config or {})
        self.approval_mode_reader = approval_mode_reader or (
            lambda: normalize_ai_tool_approval_mode(self.app_config.get("ai_tool_approval_mode", "ask"))
        )
        self.message_store = message_store
        self.toolset = toolset
        self.call_store = call_store or AgentCallStore(message_store.db)
        self.factory = factory or AiAgentFactory(
            app_dir=self.app_dir,
            app_config=self.app_config,
        )

    def instruction_sections(self) -> dict[str, str]:
        """先给目标与判断方法，再装配执行契约、领域规则、个人偏好和答复要求。"""
        return load_instruction_sections(
            user=load_user_agent_instructions(self.app_dir),
            tool_names=GLOBAL_CHAT_TOOL_NAMES,
        )

    def instructions(self) -> str:
        return "\n\n".join(filter(None, self.instruction_sections().values()))

    def trusted_history(self, conversation_id: str) -> list:
        history = self.message_store.get(conversation_id)
        return history.model_messages() if history else []

    @asynccontextmanager
    async def open_chat_run(
        self,
        *,
        conversation_id: str,
        new_messages=(),
        client_message_id="",
        model_override=None,
    ):
        history = self.message_store.get(conversation_id)
        messages = history.model_messages() if history else []
        support = AgentRunStorage(
            self.call_store,
            conversation_id,
            messages,
            history.history_version if history else 0,
            approval_mode_reader=self.approval_mode_reader,
        )
        pending = self.call_store.pending(conversation_id)
        if pending is not None and not self.call_store.ready(conversation_id):
            raise ValueError(
                "原生 Deferred 的结果尚未齐备；用户消息已接收，恢复时应用。"
            )
        if pending:
            support.resume_deferred(pending[0])
        resumed_usage = (
            None
            if pending and _is_user_input_only_deferred(pending[0])
            else (pending[2] if pending else None)
        )
        async with self.factory.open_stream_run(
            profile=GLOBAL_CHAT_PROFILE,
            instructions=self.instructions(),
            output_validator=validate_chat_output,
            toolset=self.toolset,
            conversation_id=conversation_id,
            message_history=messages,
            deferred_tool_results=pending[1] if pending else None,
            usage=resumed_usage,
            run_support=support,
            actor_id=GLOBAL_CHAT_ACTOR_ID,
            tenant_id=GLOBAL_CHAT_TENANT_ID,
            business_scope={
                "conversation_id": conversation_id,
                "chat_image_input": "disabled" if chat_image_reason(self.app_config) else "enabled",
            },
            idempotency_context={
                "conversation_id": conversation_id,
                "message_id": client_message_id,
            },
            model_override=model_override,
        ) as session:
            yield session

    def dump_messages_for_conversation(self, conversation_id: str):
        history = self.message_store.get(conversation_id)
        return history.model_messages() if history else None
