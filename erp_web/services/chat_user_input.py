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
    """执行任务完成全部独立步骤后，若仍有阻塞项需用户补资料（如缺真实库存/包装）或做决定（如重复变体方案），用此工具合批弹出卡片等待回复（会暂停本轮，先做完不依赖答案的步骤再调用；纯查询或用户排除项不调用）。title 是摘要标题，question 是完整问题，options 是可选项。"""
    raise CallDeferred()


async def prepare_user_input(ctx: RunContext[AiAgentDependencies], definition: ToolDefinition) -> ToolDefinition | None:
    support = ctx.deps.tool_runtime.run_support
    return definition if getattr(support, "web_input", False) else None


USER_INPUT_TOOL = Tool(request_user_input, prepare=prepare_user_input)
