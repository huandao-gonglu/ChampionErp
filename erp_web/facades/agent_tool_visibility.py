"""主对话只预载通用查询和当前草稿的读取入口，其他工具由原生搜索按需发现。"""

from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition

from erp_web.services.ai_agent_dependencies import AiAgentDependencies


async def prepare_chat_tools(
    ctx: RunContext[AiAgentDependencies], tools: list[ToolDefinition],
) -> list[ToolDefinition]:
    disclosed = {"business_data_catalog", "business_data_read"}
    support = ctx.deps.tool_runtime.run_support
    if support is not None and {"product.read", "draft.read"} <= ctx.deps.permissions:
        page = support.page_context or {}
        # 当前页面的选择优先，避免上一轮的多个目标把单份查询变成批量查询。
        if draft_id := page.get("draft_id"):
            draft_ids = (draft_id,)
        elif "selected_draft_ids" in page:
            draft_ids = page["selected_draft_ids"] or ()
        else:
            draft_ids = support.target_draft_ids
        if draft_ids:
            # 素材选择和待采用状态只在草稿摘要中，属性读取无法替代。
            disclosed.add("draft_read")
            disclosed.add("draft_attributes_read_batch" if len(set(draft_ids)) > 1 else "draft_attributes_read")

    # 仅提前展示已有授权入口。搜索结果与跨轮恢复仍由 ToolSearch 管理。
    return [replace(tool, defer_loading=False) if tool.name in disclosed else tool for tool in tools]
