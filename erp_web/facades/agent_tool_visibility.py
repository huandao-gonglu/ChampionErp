"""主对话提供通用读取入口，并按包装缺项调整原生工具可见性。"""

from asyncio import to_thread
from dataclasses import replace
from functools import lru_cache

from pydantic_ai import RunContext
from pydantic_ai.messages import ToolCallPart, ToolReturnPart
from pydantic_ai.tools import ToolDefinition

from erp_web.product_model.sku_model import PACKAGE_FIELDS, positive_measurement
from erp_web.services.ai_agent_dependencies import AiAgentDependencies
from erp_web.services.ai_code_mode import iter_message_parts
from erp_web.stores.product_store import ProductStore


PACKAGE_TOOLS = frozenset({
    "product_read",
    "product_image_read",
    "draft_package_estimates_preview",
    "draft_package_estimates_propose",
    "draft_package_estimates_confirm",
})

# 多草稿批量场景首轮即常驻沙箱/工具目录，避免长上下文中途 search_tools 击穿前缀缓存。
BATCH_DRAFT_TOOLS = frozenset({
    "draft_attributes_read_batch",
    "category_match_batch",
    "category_attributes_query_batch",
    "copy_generate_batch",
    "draft_changes_apply",
    "draft_sku_variants_check_batch",
    "draft_pricing_preview_batch",
    "draft_pricing_apply_batch",
    "product_publish_validate_batch",
    "product_sku_facts_update",
})


def prepare_chat_tools(products: ProductStore):
    # 一个原生步骤可能为直接调用和 CodeMode 多次准备目录；共用这一步的业务快照。
    @lru_cache(maxsize=1)
    def missing_size(run_id: str, step: int, draft_ids: tuple[str, ...]) -> bool:
        for draft_id in draft_ids:
            content, error, _ = products.load_draft_content(draft_id)
            if error:
                continue
            selected = {row["sku_id"] for row in content["draft"]["sku_items"] if row.get("selected")}
            for sku in content["product"]["sku_items"]:
                if sku["id"] in selected and sku.get("active", True) and any(
                    positive_measurement(sku["package_dimensions"].get(edge)) is None for edge in PACKAGE_FIELDS[:3]
                ):
                    return True
        return False

    async def prepare(ctx: RunContext[AiAgentDependencies], tools: list[ToolDefinition]) -> list[ToolDefinition]:
        # 通用读取是稳定的基础入口，避免为普通查询搜索出一批无关业务工具。
        disclosed: set[str] = {'business_data_catalog', 'business_data_read'}
        support = ctx.deps.tool_runtime.run_support
        if support is None or not {"product.read", "draft.read"} <= ctx.deps.permissions:
            return [replace(tool, defer_loading=False) if tool.name in disclosed else tool for tool in tools]
        page = support.page_context or {}
        draft_ids = support.target_draft_ids or (
            (page["draft_id"],) if page.get("draft_id") else tuple(page.get("selected_draft_ids") or ())
        )
        batch_disclosed = bool(getattr(support, "_batch_draft_tools_disclosed", False)) or len(draft_ids) >= 2
        package_disclosed = bool(getattr(support, "_package_tools_disclosed", False))
        # 用户也可以在文字中指定其他草稿。跨整个会话扫描实际业务回执（不因用户回答 request_user_input 截断）。
        # 仅当观察到 >= 2 份不同草稿时才常驻 BATCH_DRAFT_TOOLS，避免单草稿调用单个 *_batch 或 draft_changes_apply
        # 中途展开其余批量工具、击穿前缀缓存。
        observed_ids: dict[str, None] = {str(item): None for item in draft_ids if item}
        if not package_disclosed or not batch_disclosed:
            for message in reversed(ctx.messages):
                meta = getattr(message, "metadata", None)
                if isinstance(meta, dict):
                    msg_page = meta.get("page_context") or {}
                    if isinstance(msg_page, dict):
                        if msg_page.get("draft_id"):
                            observed_ids.setdefault(str(msg_page["draft_id"]), None)
                        for item in msg_page.get("selected_draft_ids") or ():
                            if item:
                                observed_ids.setdefault(str(item), None)
                for part in iter_message_parts(message):
                    if isinstance(part, (ToolCallPart, ToolReturnPart)):
                        if part.tool_name in PACKAGE_TOOLS:
                            package_disclosed = True
                    if not isinstance(part, ToolReturnPart) or not isinstance(part.content, dict):
                        continue
                    if part.tool_name == "draft_read":
                        draft = part.content.get("draft") or {}
                        if draft_id := draft.get("draft_id"):
                            observed_ids.setdefault(str(draft_id), None)
                    elif part.tool_name == "draft_pricing_preview":
                        error = part.content.get("error") or {}
                        if error.get("code") == "PRICING_INPUT_INVALID" and (draft_id := (error.get("details") or {}).get("draft_id")):
                            observed_ids.setdefault(str(draft_id), None)
                    elif part.tool_name in BATCH_DRAFT_TOOLS:
                        for item in part.content.get("items") or ():
                            if isinstance(item, dict) and (draft_id := item.get("draft_id")):
                                observed_ids.setdefault(str(draft_id), None)
                if len(observed_ids) >= 2:
                    batch_disclosed = True
                if (package_disclosed and batch_disclosed) or len(observed_ids) >= 50:
                    break
        if batch_disclosed:
            support._batch_draft_tools_disclosed = True
            disclosed.update(BATCH_DRAFT_TOOLS)
        all_draft_ids = tuple(observed_ids)
        if not package_disclosed and all_draft_ids and await to_thread(missing_size, ctx.run_id, ctx.run_step, all_draft_ids):
            package_disclosed = True
        if package_disclosed:
            support._package_tools_disclosed = True
            disclosed.update(PACKAGE_TOOLS)
        return [replace(tool, defer_loading=False) if tool.name in disclosed else tool for tool in tools]

    return prepare
