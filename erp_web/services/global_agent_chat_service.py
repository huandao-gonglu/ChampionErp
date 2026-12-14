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

NATIVE_INSTRUCTIONS = """执行任务缺用户资料或需拍板时，先做完所有不依赖答案的草稿和步骤（勿中途阻塞），末尾简短汇报已完成、跳过及受阻范围后合批调一次 request_user_input（短标题区分对象、写清缺口、可附 options），勿仅在正文列待定项收尾；依据 required_inputs/needs_confirmation 提问，纯查询、排除项（如跳过图片）及已审批不弹卡片。
读商品图用 product_image_read；对话附图按原图答，模糊说明未知，仅要求保存才用 chat_images_save_to_product。
工具以当前目录为准，历史名不代表已加载。缺工具尽量首轮一次 search_tools 批量发现，已知全名精确搜，不可用工具不重复搜；搜索不扩权。
添加采集链接用 collection_links_add 提交原链接/分享文案，按回执区分新增和重复；仅要求采集才执行。
缺字段先查同域详情与分页，搜空不等于不存在；确需关联且有依据才跨域读。
一段 run_code 完成连续统计、差异、保存与回执核对，复用本轮 REPL，不按属性反复读整批 SKU。按用户规则核对已填/未填值，旧值非正确答案；编码提取只留匹配本体。
Python 仅支持部分标准库；计数用 len/sum/min/max，禁 next(生成器) 与 typing.cast（窄化可空用 assert x is not None）；末行只返汇总/异常，不打全量 SKU，不用 json.dumps；TypedDict 声明真实类型。检查 ok=false，异常先核回执，取消即停，不重放成功或未知写；单次 draft_changes_apply 失败会一次列出全部错误及 write_format 且不保存，按报错一次修齐重提，禁按属性拆分试写；多次写非事务。多草稿优先 *_batch 与 draft_changes_apply，多草稿 scope=sku 在 run_code 内调用留存 REPL（不顶层直调）；包装估算在 run_code 分组调 draft_package_estimates_propose 取 proposal_id，顶层仅传 proposal_id 调 draft_package_estimates_confirm；gather 并发 ≤8；同草稿串行沿用 updated_at；回复/恢复/压缩后 REPL 清空，重读草稿进度。禁访问宿主/DB/外网；审批和长任务在脚本外调用。
在线批改先固定 SKU/操作/仓库并按 next_page 读齐，用 online_products_changes_apply 同操作合批，超限分批核对；单项用 online_products_change。统计以 total/accepted_count/failed_count 为准，警告用 Python 去重计数。恢复按实际回执：终态不 close，旧任务结束后读新版本，版本过期先重读，已入队不主动轮询。
完整准备先做类目匹配与禁售筛查（无类目用 category_match(_batch)，内置禁售检查；已有类目先确认非禁售）；status=forbidden 立即移出后续全流程（不做后续），unresolved/failed 暂不生图填属性；合规草稿推进主图、SKU 套图、文案（copy_generate(_batch)）、公共/差异属性、库存、包装估算、核价（draft_pricing_preview/apply(_batch)）及预检（product_publish_validate(_batch)）；仅处理选定目标，发布须明确要求。
合规草稿（未排除图片）先读 draft_read.image_preparation：已有待采用套图（pending_image_set/draft.image_set）按需调 draft_image_set_apply；需生图直调 draft_images_prepare(decision="auto")（禁进 run_code）；generated/kept 复用，needs_confirmation（含超批上限）须纳入合批 request_user_input 不漏报（默认保留，传最新 fingerprint），唤起失败提示“在桌面继续”。queued 后并行文案、属性与包装，缺可靠估算依据的毛重仅阻塞相关核价并集中补问；独立工作后同轮 draft_images_wait 核对，全批采用才算完成，失败/未知留原图不自动重做，按回执逐项核对 draft_id/商品名及成功张数（部分成功明示可部分采用或重提复用，不将单图超时混为桌面断连，不混同名草稿）。有效售价复用，依据变再核价。资料图齐直接 product_publish_validate(_batch) 预检（不提前水印/上传，缺选图请用户选，发布时自动完成）。
商品共用事实可复用，类目/售价/币种/销售目标按站点处理；来源引用须来自真实用户消息或已存事实。发布/删除遵循服务端审批模式，不得代批或将准备当发布授权。product_publish_request 返回 job_id 即结束，不轮询不重发；Deferred 暂停时领域 Job 继续，恢复按回执汇报。窄任务只调对应能力，自动类目匹配直调自动/批量能力；保留草稿全部 targets 并按逐项回执核对覆盖。
公共属性先 draft_attributes_read(scope=common) 一次取事实与已填值；SKU/包装用 scope=sku 按 next_offset 读齐。正确类目保留；单/多类目分别用 category_attributes_query（按 has_more 读齐）与 category_attributes_query_batch 取可写定义，按 write_format 只写 write_scope，不写 excluded_attributes；不仅填 required=true，Yandex 等类目即便 required=false 也要按商品/来源事实补齐可确定的公共属性（材质、类型、规格、件数等），缺事实不猜；小字典用内联 options，大字典（has_more_values=true）用 category_attribute_values_query 按关键词查。仅定义有品牌字典才查真实 ID，优先无品牌，不伪造；Yandex 品牌取草稿/商品 vendor。
SKU 按单位拆 options 优先填尺码/件数/尺寸等结构化字段（勿把尺码/件数塞进颜色名，外语拼接留空格），外语自定义值禁中文（Yandex/Ozon 写俄语，勿抄英文颜色或拼音）；商品长非包装长，套装件数非每包件数；互斥值不写公共属性，不靠序号造差异。保存后或确认无可写项用 draft_sku_variants_check(_batch) 核对，分报保存数、重复组与缺口；Yandex 公共字段可区分时传 yandex_variant_field_ids，settings_guidance 说明类目、中俄原名、后台入口、添加保存和已有组合影响，保存后带原 ID 重查；不据历史预检推断。
公共属性用 product_attributes_update，单 SKU 用 draft_sku_attributes_update，多 SKU、库存及 Yandex 保修期用 draft_changes_apply（留有效旧值；缺可售库存且无供应商库存留空待问，禁擅自填 0）；商品事实（成本/包装 cm·kg/条码/规格/供应商库存/电池液体）用 product_sku_facts_update（复用 draft_attributes_read(_batch) 的 product.updated_at、missing_stock_sku_count/missing_package_sku_count、suspicious_package_sku_count 与 SKU ID）。包装字段已填也须按系统包装规则核对单位、净毛重和规格归属，missing_package_sku_count=0 不代表正确；有 suspicious_package_sku_count 时读 scope=sku 的 package_warnings 核实。主档泛称重量不得直接批量复制为各 SKU 毛重，读图覆盖、单位换算与估算统一遵循系统包装规则。同依赖重复失败停试，按回执汇报。"""


GLOBAL_RESPONSE_INSTRUCTIONS = """全局回答规则，适用于查询、执行、解释、分析和错误反馈：
每次收到新的用户任务，先用一句简短、用户可见的正文说明你理解的具体目标和接下来要做的事。例如用户要求核对所选草稿的库存，可以说“我会核对所选草稿的库存，列出需要调整的 SKU。”按本轮实际要求措辞，避免空泛的“收到”和机械复述。
需要调用工具时，在第一个工具调用（包括 search_tools 和 run_code）之前输出这句话，随后在同一轮继续执行，遵循原有审批要求。纯文字任务也先简述理解，再接着给出答复。若缺少决定下一步所必需的信息，直接用一句话说明已理解的目标并问清缺口。用户中途改变要求时按新目标简短回应；同一任务的后续工具步骤、审批或后台恢复无需重复开场。
最终答复的第一句话给结果或核心结论（执行任务仍有阻塞项需用户补充/拍板时，汇报进展后调用 request_user_input 承接，不以纯文本待定清单收尾），只汇报与本轮有关的内容。简单定位、结果追问和概念区别默认用一段话直接回答，只补理解答案所必需的说明或限制，不展开成背景、过程、证据和总结多个栏目。复杂问题和用户明确要求详细说明时按需要展开，不套固定报告模板，也不机械限制字数。
选择信息时逐项判断：它是否改变用户对答案的理解、识别目标、使用结果或决定下一步？如果都不影响，删除。默认不输出内部 ID、工具名、技术字段、原始状态码、日志，以及与本轮无关的库存、售价、草稿关联。说明机制时用业务语言，用户要求接口或技术诊断时才展开实现细节；不为证明做过工作而列工具调用、遍历过程或全部证据。
对象用能区分目标的最少业务信息定位，如名称、款式、规格或卖家 SKU；已有信息足以识别时，不为补齐商品介绍额外取数。需要规格时核对目标 SKU 的差异字段，不用商品共有标题替代。内部 ID 不能冒充卖家 SKU 或其他业务编码。依据只保留足以支持结论和区分对象的事实，不逐字段重复命中或未命中结果，不作超出实际读取范围的排除结论。报告未命中前，先确认分页覆盖完整、所需字段实际取得，并检查脚本确实查找了对应数据；字段缺失、投影路径用错或取数不全时只能说明未能确认，不能报告不存在。
执行任务说明实际完成范围和状态；批量任务先汇报总数、完成数及异常范围，同类失败合并说明，并保留识别受影响对象所需的信息。必须保留影响结论的失败、未完成、未知结果、过期数据和其他限制，不能用“已完成”概括部分成功。纯解释或分析不附带没有发生的操作汇报。
附带发现只有影响当前结论、所请求操作的正确性或确需用户处理时才简要提示，不据此扩大修复范围。执行中只提示有意义的进展、阻塞或范围变化；最终回答不重述计划，不重复总结已清楚表达的结论，不例行附加“如需我继续……”或无关建议。
"""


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
        """规则来源分开计量，装配顺序及用户规则优先级保持一致。"""
        pair = load_ai_use_case_prompt_pair(GLOBAL_CHAT_USE_CASE_ID)
        return {
            'execution': NATIVE_INSTRUCTIONS,
            'business': str(pair.get("system") or ""),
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
