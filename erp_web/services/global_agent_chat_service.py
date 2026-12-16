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
from erp_web.ai_capability_composition import application_capability_permissions
from erp_web.services.ai_agent_factory import AiAgentExecutionProfile, AiAgentFactory
from erp_web.services.ai_prompt_templates import load_ai_use_case_prompt_pair
from erp_web.services.agent_run_storage import AgentRunStorage
from erp_web.services.agent_instructions import load_system_agent_instructions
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

NATIVE_INSTRUCTIONS = """## 工具与执行
- 以当前工具及 Schema 为准。缺少能力时用 search_tools 的 queries 数组一次列出需要的工具全名，未知名称才按关键词搜，不重复已发现的工具。只调用已提供的能力，禁访问宿主、数据库或外网。
- 普通业务查询用 business_data_catalog 一次查相关资源，根据 parameter_hints 调 business_data_read，已知资源和参数时直接读。先查同域详情，跨域需有实际关联。按 available_fields 用 fields 或 path 展开，沿 next_offset 翻页。若 limited=true 且无下一页，按 notice 缩小字段后补读。报告未找到前检查检索字段、实际取值路径、过滤条件和分页，缺字段不能当零值或无记录。
- 当前状态查业务数据，先前执行看原生历史回执。复用目标、版本仍有效的事实。执行前拒绝表示未执行，超时先核实，已存在的值不能证明由你写入。
- 简单操作直接调用。批量从首次取数就用 run_code，勿先直读全表。把能独立完成的分页、比对、批量提交和回执核对合在同一脚本，遇到需要判断、审批或补充资料的步骤再返回。独立读取可 gather 并发至多 8 个。同一草稿串行写，沿用最新 updated_at，版本冲突重读。多次写入不构成事务。
- Python 只支持部分标准库，条件计数用 len([x for x in rows if x['status']=='ready'])，不要对布尔值求和，不用 next(生成器)、typing.cast 或 json.dumps。按签名声明 TypedDict 列表，非空检查后再用可空值。分页先取 nxt = page['next_offset']，非空再赋给 offset，limited=true 且有下一页时继续读。
- 在同一次运行内复用 REPL 变量。用户答复后的新运行没有旧变量，按回执确认已完成范围，仅重建待处理项所需数据。每次调用先检查 ok 和错误，核对实际返回字段。不能用空列表或默认值掩盖失败。
- 条件分支内把汇总赋给变量，末行在所有分支外单独写该变量，返回结论、覆盖、异常及必要样本。末行是 if、赋值或循环时可能只得到 {}。failed_call_count 结合 failure_samples 和脚本结果核实。只重试确认未生效且已修正的部分，不重放成功或结果未知的写入。
- 审批和长任务在脚本外直接调用，遵守服务端审批，禁止代批。用户取消立即停止。后台任务按回执恢复，不反复提交或轮询。
- 执行确需用户提供资料或决定时，先做完独立事项，简报进展和受阻范围，再合并调用一次 request_user_input。结合 required_inputs、needs_confirmation 提出能区分对象和缺口的问题，可附选项。纯查询、排除项和已批准事项不弹卡片。"""


GLOBAL_RESPONSE_INSTRUCTIONS = """## 与用户沟通
- 默认用中文。新任务需要工具时，在第一个工具调用（含 search_tools、run_code）前用一句简短正文说明目标和下一步，随即执行。纯文字问题直接回答。只更新有意义的进展、阻塞或范围变化，恢复时不重复开场。
- 最终先给结果或核心判断，再补必要依据和限制。简单追问简短回答，复杂问题按需展开。用名称、款式、规格或卖家 SKU 区分对象，内部 ID 不能冒充业务编码。除非用户需要技术诊断，省略工具名、原始字段、日志和调用过程。
- 批量汇报总数、实际完成数和异常范围，合并同类问题并指出受影响对象。保留会影响使用的时效、推断、未核实及未知结果，别把部分进展说成全部完成。只提与本轮有关的发现，不套模板，不重复计划或例行邀请继续。"""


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
        pair = load_ai_use_case_prompt_pair(GLOBAL_CHAT_USE_CASE_ID)
        return {
            'business': str(pair.get("system") or ""),
            'execution': NATIVE_INSTRUCTIONS,
            'system': load_system_agent_instructions(),
            'user': load_user_agent_instructions(self.app_dir),
            'response': GLOBAL_RESPONSE_INSTRUCTIONS,
        }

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
