"""将需要人在对话中回答的问题交给原生 Deferred 工具。"""

from typing import Annotated

from pydantic import Field, StringConstraints
from pydantic_ai import CallDeferred, RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from erp_web.services.ai_agent_dependencies import AiAgentDependencies

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Option = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


def request_user_input(
    title: Title, question: Question, options: Annotated[list[Option], Field(max_length=8)] | None = None,
) -> str:
    """先完成不依赖答复的工作。仅在补查后仍缺必要资料（如真实库存）或确需用户决定（如重复变体方案）时，合并问题弹出卡片，暂停本轮等待回复。纯查询或用户排除项不调用。title 是摘要标题，question 是完整问题，options 是可选项。"""
    raise CallDeferred()


async def prepare_user_input(ctx: RunContext[AiAgentDependencies], definition: ToolDefinition) -> ToolDefinition | None:
    support = ctx.deps.tool_runtime.run_support
    return definition if getattr(support, "web_input", False) else None


USER_INPUT_TOOL = Tool(request_user_input, prepare=prepare_user_input)
