"""主 Agent 的领域能力装配；不决定下一步工具或管理 Agent 生命周期。"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

from pydantic import ValidationError
from pydantic_ai.messages import ToolReturnPart

from erp_web.context import AppContext, get_context
from erp_web.schemas.image_capabilities import ProductImageReadResult
from erp_web.business_query_composition import build_business_data_catalog
from erp_web.runtime_units.business_data_capabilities import BusinessDataScope
from erp_web.runtime_units.sku_image_readings import SkuImageReadings
from erp_web.facades import alibaba_self_purchase_facade, order_procurement_facade, order_notification_facade
from erp_web.runtime_units.order_capability_support import OrderCapabilityScope
from erp_web.runtime_units.order_chat_capabilities import OrderChatCapabilityScope
from erp_web.facades import order_chat_facade
from erp_web.facades.agent_draft_scope import authorized_draft_ids
from erp_web.facades.agent_tool_visibility import prepare_chat_tools
from erp_web.runtime_units.conversation_fact_capabilities import ConversationFactScope
from erp_web.runtime_units.user_agents_capability import UserAgentsScope
from erp_web.runtime_units.online_product_capabilities import ONLINE_PRODUCT_JOB_TYPE, OnlineProductCapabilityScope
from erp_web.runtime_units.online_product_job_reader import OnlineProductJobReader
from erp_web.facades.category_match_facade import (
    match_category as run_category_match,
)
from erp_web.runtime_units.category_capabilities import CategoryCapabilityScope
from erp_web.runtime_units.category_query_capabilities import (
    CategoryQueryCapabilityScope,
)
from erp_web.runtime_units.category_store import (
    fetch_category_attribute_page,
    fetch_category_attribute_values,
    fetch_category_record,
    search_categories_live,
)
from erp_web.runtime_units.collect_capabilities import CollectCapabilityScope
from erp_web.runtime_units.collect_helpers import (
    claim_products_to_markets,
    claim_products_to_platforms,
    normalize_collect_mode,
    parse_collect_urls,
)
from erp_web.runtime_units.content_capabilities import ContentCapabilityScope
from erp_web.runtime_units.copy_generation import generate_ai_copy_bundle
from erp_web.runtime_units.draft_capabilities import DraftQueryCapabilityScope
from erp_web.runtime_units.draft_publish_context import (
    load_required_draft_publish_context,
)
from erp_web.runtime_units.image_capabilities import (
    DRAFT_IMAGE_JOB_TYPE,
    ImageCapabilityScope,
    prepare_image_desktop_handoff,
)
from erp_web.runtime_units.market_prepare_capabilities import (
    MarketPrepareCapabilityScope,
)
from erp_web.facades.order_notification_facade import query_orders
from erp_web.runtime_units.platform_query_capabilities import (
    PlatformQueryCapabilityScope,
)
from erp_web.runtime_units.draft_pricing_capabilities import (
    BundleSimulationCapabilityScope,
    DraftPricingCapabilityScope,
)
from erp_web.runtime_units.upc_capabilities import (
    UpcCapabilityScope,
)
from erp_web.runtime_units.package_estimate_capabilities import PackageEstimateScope
from erp_web.runtime_units.product_capabilities import ProductCapabilityScope
from erp_web.runtime_units.product_write_capabilities import (
    ProductWriteCapabilityScope,
)
from erp_web.runtime_units.publish_bus import load_publish_logs
from erp_web.runtime_units.publish_capabilities import PublishCapabilityScope
from erp_web.runtime_units.source_collect_workflows import (
    collect_1688_payload_service,
    collect_batch_products,
    collect_source_product,
)
from erp_web.runtime_units.domain_job_readers import DraftImageJobStatusReader, DraftVideoJobStatusReader
from erp_web.schemas.video_capabilities import DRAFT_VIDEO_JOB_TYPE
from erp_web.runtime_units.video_capabilities import VideoCapabilityScope
from .translation_facade import text_translate_payload
from erp_web.stores.video_job_store import VideoJobStore
from erp_web.services.video_preparation_view import preparation_view
from erp_web.runtime_units.store_auth_capabilities import StoreAuthCapabilityScope
from erp_web.runtime_units.store_credentials import test_store_auth
from erp_web.ai_capability_composition import (
    application_capability_permissions,
    bind_global_chat_toolset as bind_chat_capabilities,
)
from erp_web.services import ai_model_config
from erp_web.services.ai_code_mode import iter_message_parts
from erp_web.services.ai_tool_catalog import AiToolBindingScope
from erp_web.services.ai_tool_registry import AiToolSet, deadline_aware_tool_executor
from erp_web.services.collection_link_resolution import add_collection_links
from erp_web.services.desktop_connection_service import desktop_unavailable_reason
from erp_web.services.gemini_canvas_runtime import is_canvas_model
from erp_web.services.chat_images import chat_image_reason
from erp_web.services.operation_availability import model_platform_reason


ResponseWithStatus = tuple[dict[str, Any], int]
logger = logging.getLogger(__name__)

GLOBAL_CHAT_TOOLSET_ID = "global.chat"


def global_chat_permissions() -> frozenset[str]:
    """主 Agent Execution Profile 的可信权限集合。"""

    return application_capability_permissions()


def build_capability_binding_scope(
    context: AppContext, *, chat_config: dict | None = None,
) -> AiToolBindingScope:
    """从 AppContext 装配全部领域 Capability 的可信 Scope provider。"""

    def image_history(conversation_id: str) -> Iterator[ProductImageReadResult]:
        history = context.pydantic_messages.get(conversation_id)
        if not history:
            return
        for message in history.model_messages():
            for part in iter_message_parts(message):
                if (isinstance(part, ToolReturnPart) and part.tool_name == "product_image_read"
                        and part.outcome == "success" and isinstance(part.content, dict)
                        and (part.content.get("evidence_key") or part.content.get("measurements"))):
                    try:
                        yield ProductImageReadResult.model_validate(part.content)
                    except ValidationError:
                        # 旧版或不完整的回执不能用作写入凭据。
                        continue

    sku_readings = SkuImageReadings(history=image_history, digest=lambda item: context.sku_ocr.originals.digest(item))
    return AiToolBindingScope(
        {
            BusinessDataScope: BusinessDataScope(lambda: build_business_data_catalog(context)),
            OrderChatCapabilityScope: OrderChatCapabilityScope(service=lambda: order_chat_facade.create_service(context)),
            OrderCapabilityScope: OrderCapabilityScope(
                orders=lambda: context.order_notifications,
                procurement=lambda: context.order_procurement,
                fulfillment=lambda: context.fulfillment,
                purchase=lambda: alibaba_self_purchase_facade.create_service(context),
                summary=lambda: order_notification_facade.summary(context=context),
                procurement_command=lambda action, body: order_procurement_facade.command(action, body, context=context),
                purchase_command=lambda action, body: alibaba_self_purchase_facade.command(action, body, context=context),
                purchase_query=lambda body: order_procurement_facade.query_purchase(body, context=context),
                purchase_sync=lambda body: order_procurement_facade.sync_purchase(body, context=context),
            ),
            OnlineProductCapabilityScope: OnlineProductCapabilityScope(lambda: context.online_products),
            ConversationFactScope: ConversationFactScope(
                context.agent_calls, context.chat_turn_claims
            ),
            UserAgentsScope: UserAgentsScope(context.config.user_agents, context.config.save_user_agents),
            ProductCapabilityScope: ProductCapabilityScope(
                products=context.products,
            ),
            CategoryCapabilityScope: CategoryCapabilityScope(
                products=context.products,
                matcher=run_category_match,
            ),
            MarketPrepareCapabilityScope: MarketPrepareCapabilityScope(
                products=context.products,
                category_matcher=run_category_match,
                claim_target_drafts=(
                    lambda product_ids, platforms: claim_products_to_platforms(
                        product_ids,
                        platforms,
                        context=context,
                    )
                ),
                copy_generator=(
                    lambda product, source_platform, target_market, language, mode, app_config: (
                        generate_ai_copy_bundle(
                            product,
                            source_platform,
                            target_market,
                            language,
                            mode,
                            app_config,
                            app_dir=context.paths.app_dir,
                        )
                    )
                ),
                app_config_loader=context.config.load_app_config,
            ),
            PublishCapabilityScope: PublishCapabilityScope(
                context=context,
                publishing_bus=context.publishing_bus,
            ),
            DraftQueryCapabilityScope: DraftQueryCapabilityScope(
                products=context.products,
                draft_snapshots=context.draft_query_snapshots,
            ),
            PlatformQueryCapabilityScope: PlatformQueryCapabilityScope(
                products=context.products,
                orders_loader=lambda **query: query_orders(context=context, **query),
                publish_logs_loader=load_publish_logs,
                publishing_bus=context.publishing_bus,
            ),
            CategoryQueryCapabilityScope: CategoryQueryCapabilityScope(
                searcher=search_categories_live,
                attributes_loader=fetch_category_attribute_page,
                attribute_values_loader=fetch_category_attribute_values,
                record_loader=fetch_category_record,
                draft_context_loader=(
                    lambda body: load_required_draft_publish_context(
                        body,
                        context=context,
                    )
                ),
                product_loader=context.products.load_required_product_from_body,
            ),
            PackageEstimateScope: PackageEstimateScope(
                context.products,
                lambda platform: context.tariffs.load(platform),
                proposals=context.pricing_cache.package_proposals,

            ),
            DraftPricingCapabilityScope: DraftPricingCapabilityScope(
                products=context.products,
            ),
            BundleSimulationCapabilityScope: BundleSimulationCapabilityScope(
                products=context.products,
                simulations=context.bundle_simulations,
            ),
            UpcCapabilityScope: UpcCapabilityScope(
                products=context.products,
                database=context.db,
            ),
            StoreAuthCapabilityScope: StoreAuthCapabilityScope(
                checklist_loader=context.config.mercadolibre_auth_checklist,
                auth_tester=test_store_auth,
            ),
            ProductWriteCapabilityScope: ProductWriteCapabilityScope(
                products=context.products,
                image_batches=context.image_batches,
                video_summary=lambda product, draft: preparation_view(context, product, draft),
                sku_readings=sku_readings,
            ),
            ContentCapabilityScope: ContentCapabilityScope(
                products=context.products,
                app_config_loader=context.config.load_app_config,
            ),
            VideoCapabilityScope: VideoCapabilityScope(context=context, translate=text_translate_payload),
            ImageCapabilityScope: ImageCapabilityScope(
                context=context, chat_config=chat_config, sku_readings=sku_readings,
            ),
            CollectCapabilityScope: CollectCapabilityScope(
                link_adder=lambda entries, before_save: add_collection_links(
                    entries, store=context.collection_links, before_save=before_save,
                ),
                source_collector=(
                    lambda url, mode, platform, claim_platforms: collect_source_product(
                        url,
                        mode,
                        platform or None,
                        list(claim_platforms) or None,
                    )
                ),
                batch_collector=(
                    lambda urls, mode, platform, claim_platforms: (
                        collect_batch_products(
                            list(urls),
                            mode,
                            platform or None,
                            list(claim_platforms) or None,
                        )
                    )
                ),
                online_1688_collector=collect_1688_payload_service,
                claimer=(
                    lambda product_ids, targets: claim_products_to_markets(
                        product_ids,
                        targets,
                        context=context,
                    )
                ),
            ),
        }
    )


def build_job_status_readers(
    context: AppContext | None = None,
) -> dict[str, Any]:
    """装配按 job_type 注册的通用 Job 状态读取器（生命周期 + 进度展示）。"""

    active_context = context or get_context()
    def _draft_label(draft_id: str) -> str:
        draft = active_context.products.draft_record(draft_id)
        if not draft:
            return ""
        title = str(draft.get("title") or "").strip()
        if title:
            return title
        product = active_context.products.load_product_from_index(str(draft.get("product_id") or ""), "")
        return str((product or {}).get("name") or (product or {}).get("title") or "").strip()

    return {
        ONLINE_PRODUCT_JOB_TYPE: OnlineProductJobReader(OnlineProductCapabilityScope(lambda: active_context.online_products).job),
        DRAFT_VIDEO_JOB_TYPE: DraftVideoJobStatusReader(
            VideoJobStore(active_context.paths.data_dir).get, active_context.desktop_connections.video_devices),
        DRAFT_IMAGE_JOB_TYPE: DraftImageJobStatusReader(
            lambda key: active_context.image_batches.preparation(key),
            lambda key: active_context.image_batches.get(key),
            load_wait_group=lambda key: active_context.image_batches.wait_group(key),
            load_label=_draft_label,
        ),
    }


def build_global_chat_toolset(context: AppContext | None = None, *, chat_config: dict | None = None) -> AiToolSet:
    active = context or get_context()
    toolset = bind_chat_capabilities(
        scope=build_capability_binding_scope(active, chat_config=chat_config),
        declared_permissions=global_chat_permissions(),
    )

    # 声明业务工具与执行依赖的关系；工具搜索、直接调用和后台投递共用 binding。
    model_dependencies = {
        'text_translate': 'text.translate', 'copy_generate': 'copy.generate',
        'copy_generate_batch': 'copy.generate', 'category_match': 'category.product_match',
        'category_match_batch': 'category.product_match',
    }

    def availability(name):
        if name == "product_image_read":
            return lambda _: chat_image_reason(chat_config if chat_config is not None else active.config.load_app_config())
        if name in model_dependencies:
            return lambda _: model_platform_reason(active.config.load_app_config(), model_dependencies[name])
        if name in {'source_collect', 'collect_batch'}:
            def collect_mode_reason(args):
                if args is None:
                    return ''
                try:
                    normalize_collect_mode(args.get('mode') or 'browser')
                except ValueError as exc:
                    return str(exc)
                return ''
            return collect_mode_reason
        return None

    image_desktop_tools = {
        'draft_images_prepare': '准备草稿套图',
        'image_translate': '翻译图片',
        'image_edit': 'AI 修改图片',
    }
    collect_desktop_tools = {
        'collect_1688': '采集 1688 商品',
        'source_collect': '采集商品链接',
        'collect_batch': '批量采集商品链接',
    }

    def desktop_policy(name):
        if name in image_desktop_tools:
            def image_policy(args):
                config = active.config.load_app_config()
                require_model = name == 'draft_images_prepare'
                if model_platform_reason(config, 'image.translate', desktop_reason='', require_model=require_model):
                    return None
                reason = model_platform_reason(
                    config, 'image.translate', desktop_reason=desktop_unavailable_reason(''), require_model=require_model,
                )
                if not reason:
                    return None
                handoff_request = prepare_image_desktop_handoff(active, name, args)
                if handoff_request is None:
                    return None
                model = ai_model_config.resolve_ai_model(config, 'image.translate')
                draft_id = str(args.get('draft_id') or '').strip()
                title = image_desktop_tools[name]
                return {
                    'delegatable': is_canvas_model(model),
                    'reason': reason,
                    'error_code': 'IMAGE_DESKTOP_REQUIRED',
                    'handoff_request': handoff_request,
                    'summary': f'{title} · 草稿 {draft_id}' if draft_id else title,
                }
            return image_policy
        if name in collect_desktop_tools:
            def collect_policy(args):
                if name != 'collect_1688':
                    try:
                        if not parse_collect_urls(args.get('urls') or args.get('url')):
                            return None
                        if normalize_collect_mode(args.get('mode') or 'browser') != 'browser':
                            return None
                    except ValueError:
                        return None
                return {
                    'delegatable': True,
                    'reason': desktop_unavailable_reason(''),
                    'error_code': 'DESKTOP_UNAVAILABLE',
                    'summary': collect_desktop_tools[name],
                }
            return collect_policy
        return None

    def guarded(binding):
        @deadline_aware_tool_executor
        def execute(arguments, execution):
            from erp_web.schemas.ai_tools import AiToolExecutionError

            if binding.definition.name in {"category_match", "draft_prepare_for_market"}:
                failures = []
                for receipt in active.agent_calls.current_turn_receipts(
                    execution.business_scope.get("conversation_id", "")
                ):
                    output = receipt["output"] or {}
                    error = output.get("error") or {}
                    previous = receipt["arguments"]
                    if (receipt["tool_name"] in {"category_match", "draft_prepare_for_market"}
                            and previous.get("target_platform") == arguments.get("target_platform")
                            and error.get("retryable")
                            and error.get("code") != "TOOL_INPUT_REQUIRED"):
                        failures.append(previous)
                if len(failures) >= 3 or sum(
                    item.get("draft_id") == arguments.get("draft_id") for item in failures
                ) >= 2:
                    raise AiToolExecutionError(
                        "CATEGORY_SERVICE_UNAVAILABLE",
                        "本轮该平台类目服务已重复失败，停止相同依赖的重试；请继续其他平台并汇总失败目标。网络恢复后可在新一轮继续。",
                        retryable=False,
                    )
            source_conversation = arguments.get("source_conversation_id")
            if source_conversation:
                claim = active.chat_turn_claims.find_for_conversation(
                    source_conversation
                )
                if (
                    claim
                    and claim.actor_id == execution.actor_id
                    and claim.tenant_id == execution.tenant_id
                ):
                    facts = active.agent_calls.user_facts(source_conversation)
                    execution = replace(
                        execution,
                        business_scope={
                            **dict(execution.business_scope),
                            "user_facts": json.dumps(facts, ensure_ascii=False),
                        },
                    )
            ids = set(
                json.loads(execution.business_scope.get("target_draft_ids", "[]"))
            )
            ids = authorized_draft_ids(
                active, execution.business_scope.get("conversation_id", ""), ids,
            )
            from erp_web.schemas.ai_tools import AiToolExecutionError

            if ids:
                product_ids = {
                    active.products.draft_record(draft_id).get("product_id")
                    for draft_id in ids
                }

                def check_targets(value):
                    if isinstance(value, dict):
                        for key, item in value.items():
                            if key in {
                                "draft_id",
                                "draft_ids",
                                "target_draft_id",
                                "product_id",
                                "product_ids",
                            }:
                                allowed = (
                                    product_ids if key.startswith("product") else ids
                                )
                                targets = item if isinstance(item, list) else [item]
                                if any(
                                    target and target not in allowed
                                    for target in targets
                                ):
                                    raise AiToolExecutionError(
                                        "DRAFT_OUTSIDE_AUTHORIZED_SCOPE",
                                        "写入对象不在用户所选草稿及其关联商品范围内。",
                                    )
                            check_targets(item)
                    elif isinstance(value, list):
                        for item in value:
                            check_targets(item)

                check_targets(arguments)
            requested_draft_ids: list[str] = []

            def _collect_draft_ids(value):
                if isinstance(value, dict):
                    for key in ("draft_id", "target_draft_id"):
                        candidate = value.get(key)
                        if isinstance(candidate, str) and candidate.strip() and candidate.strip() not in requested_draft_ids:
                            requested_draft_ids.append(candidate.strip())
                    if isinstance(value.get("draft_ids"), list):
                        for candidate in value["draft_ids"]:
                            if isinstance(candidate, str) and candidate.strip() and candidate.strip() not in requested_draft_ids:
                                requested_draft_ids.append(candidate.strip())
                    for key, item in value.items():
                        if key not in {"draft_id", "target_draft_id", "draft_ids"}:
                            _collect_draft_ids(item)
                elif isinstance(value, list):
                    for item in value:
                        _collect_draft_ids(item)

            _collect_draft_ids(arguments)
            if not requested_draft_ids and isinstance(arguments.get("proposal_id"), str):
                proposal = active.pricing_cache.package_proposals.get(arguments["proposal_id"])
                if isinstance(proposal, dict) and isinstance(proposal.get("draft_id"), str) and proposal["draft_id"].strip():
                    requested_draft_ids.append(proposal["draft_id"].strip())
            if ids and any(draft_id not in ids for draft_id in requested_draft_ids):
                raise AiToolExecutionError(
                    "DRAFT_OUTSIDE_AUTHORIZED_SCOPE", "该草稿不在用户所选范围内。"
                )
            if requested_draft_ids:
                saved: list[str] = []
                for draft_id in requested_draft_ids:
                    draft = active.products.draft_record(draft_id)
                    if not isinstance(draft, dict):
                        continue
                    for row in draft.get("sites_to_sell", []):
                        if isinstance(row, dict):
                            entry = f"{row.get('site_id') or ''}:{row.get('logistic_type') or ''}"
                            if entry not in saved:
                                saved.append(entry)
                execution = replace(
                    execution,
                    business_scope={
                        **dict(execution.business_scope),
                        "saved_user_facts": json.dumps({"sales_target": saved}),
                    },
                )
            # 模型、网络和人工等待期间不持有商品锁；Store 在局部读改写事务内互斥。
            return binding.executor(arguments, execution)

        return replace(binding, executor=execute)

    # 桌面交接和长任务登记走顶层工具，保留明确的用户选择范围、操作标识和回执。
    direct_only_tools = frozenset({
        'draft_images_prepare', 'draft_videos_prepare', 'image_translate', 'image_edit',
        'collect_1688', 'source_collect', 'collect_batch',
    })

    return AiToolSet(
        toolset_id=toolset.toolset_id,
        defer_loading=True,
        prepare_tools=prepare_chat_tools,
        bindings={
            name: replace(
                guarded(binding) if binding.definition.side_effect == "write" else binding,
                unavailable_reason=availability(name),
                direct_only=name in direct_only_tools,
                desktop_policy=desktop_policy(name),
            )
            for name, binding in toolset.bindings.items()
        },
    )
