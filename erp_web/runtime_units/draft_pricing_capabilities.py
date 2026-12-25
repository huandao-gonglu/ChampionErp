"""AI 核价薄适配：业务资料由统一草稿核价服务读取。"""
from dataclasses import dataclass
import math
from typing import Annotated, Any

from erp_web.runtime_units.bundle_pricing_simulation import (
    simulate_bundle_pricing,
    simulate_bundle_pricing_batch,
)
from erp_web.runtime_units.draft_pricing import (
    DraftPricingStore,
    apply_draft_pricing_batch,
    price_draft,
    price_drafts_batch,
)
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.bundle_simulation import (
    DraftBundlePricingSimulateBatchRequest,
    DraftBundlePricingSimulateBatchResult,
    DraftBundlePricingSimulateRequest,
    DraftBundlePricingSimulateResult,
)
from erp_web.schemas.draft_pricing import (
    DraftPricingBatchApplyRequest,
    DraftPricingBatchItemResult,
    DraftPricingBatchPreviewRequest,
    DraftPricingBatchResult,
    DraftPricingRequest,
    DraftPricingResult,
    PricingIssue,
)
from erp_web.services.ai_tool_declaration import Injected, ai_tool
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.product_model.sku_model import PACKAGE_FIELDS
from erp_web.stores.bundle_simulation_store import BundleSimulationStore


@dataclass(frozen=True)
class DraftPricingCapabilityScope:
    products: DraftPricingStore


@dataclass(frozen=True)
class BundleSimulationCapabilityScope:
    products: DraftPricingStore
    simulations: BundleSimulationStore


_MISSING_PACKAGE_GUIDANCE = (
    "已选 SKU 的发货包装边长缺失或无效，受影响款式无法核价。"
    "请按错误明细核对各款发货三边及来源，本体尺寸不能直接替代包装尺寸。"
)


def _markets_summary(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    markets: dict[str, dict[str, Any]] = {}
    for row in items:
        for quote in row["result"].get("results", []):
            key = str(quote.get("target_key") or "").lower()
            money = quote.get("applied_price") or {}
            try:
                amount = float(money.get("amount") or 0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(amount) or amount <= 0:
                continue
            market = markets.setdefault(key, {"target_key": key, "currency": money.get("currency", ""),
                "min_price": amount, "max_price": amount, "sku_count": 0})
            market["min_price"] = min(market["min_price"], amount)
            market["max_price"] = max(market["max_price"], amount)
            market["sku_count"] += 1
    return list(markets.values())


def _compact_issues(errors: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {key: str(value) for key, value in issue.items() if key in PricingIssue.model_fields}
        for issue in errors[:100]
    ]


def pricing_summary(result: dict[str, Any]) -> DraftPricingResult:
    return DraftPricingResult(draft_id=result["draft_id"], preview_id=result.get("preview_id", ""), applied=result["applied"],
        sku_count=result["sku_count"], target_count=result["target_count"], updated_at=result["updated_at"],
        markets=_markets_summary(result.get("items", [])), error_count=len(result["errors"]),
        errors=_compact_issues(result["errors"]))


def pricing_batch_summary(result: dict[str, Any]) -> DraftPricingBatchResult:
    items: list[DraftPricingBatchItemResult] = []
    for row in result.get("items", []):
        raw_errors = list(row.get("errors") or [])
        error_code = str(row.get("error_code") or "")
        error_message = str(row.get("error") or "")
        if (
            error_code == "PRICING_INPUT_INVALID"
            and any(issue.get("field") in PACKAGE_FIELDS[:3] for issue in raw_errors if isinstance(issue, dict))
        ):
            error_message = _MISSING_PACKAGE_GUIDANCE
        items.append(DraftPricingBatchItemResult(
            draft_id=str(row.get("draft_id") or ""),
            ok=bool(row.get("ok")),
            preview_id=str(row.get("preview_id") or ""),
            applied=bool(row.get("applied")),
            sku_count=int(row.get("sku_count") or 0),
            target_count=int(row.get("target_count") or 0),
            updated_at=str(row.get("updated_at") or ""),
            markets=_markets_summary(row.get("items", [])),
            error_code=error_code,
            error=error_message,
            error_count=len(raw_errors),
            errors=_compact_issues([issue for issue in raw_errors if isinstance(issue, dict)]),
        ))
    return DraftPricingBatchResult(
        total=int(result.get("total") or len(items)),
        succeeded_count=int(result.get("succeeded_count") or 0),
        failed_count=int(result.get("failed_count") or 0),
        applied=bool(result.get("applied")),
        items=items,
    )


@ai_tool(
    name="draft_pricing_preview",
    description=("预览草稿全部已选 SKU 的核价，不保存售价。系统自动读取逐 SKU 已有采购成本、包装资料及费用覆盖，"
        "无需先读取或重新提交成本。新草稿尚无核价配置时自动使用默认模板，已有配置沿用草稿快照。"
        "只提交用户明确修改的参数；国内物流填写 common.domestic_freight_cny，"
        "shipping_amount 仅表示国际运费。多份草稿优先用 draft_pricing_preview_batch。"
        "估算包装按 high 端核价，渠道和发布仓一致且两端售价差不超过 1% 才算档内锁定，待核定不阻断应用或发布。"
        "解释已有结果用 business_data_read 读取 draft.pricing，params 含 draft_id 与可选 preview_id，不重新核价。"),
    permission="pricing.read", side_effect="none", recovery_policy="retry_safe", version="1",
)
def draft_pricing_preview(request: DraftPricingRequest, scope: Annotated[DraftPricingCapabilityScope, Injected()]) -> DraftPricingResult:
    try:
        return pricing_summary(price_draft(request, product_store=scope.products))
    except BusinessCapabilityError as exc:
        issues = (exc.details or {}).get("errors", ())
        if exc.code != "PRICING_INPUT_INVALID" or not any(issue.get("field") in PACKAGE_FIELDS[:3] for issue in issues):
            raise
        raise BusinessCapabilityError(exc.code, _MISSING_PACKAGE_GUIDANCE, details=exc.details) from exc


@ai_tool(
    name="draft_pricing_preview_batch",
    description=("批量预览多份草稿全部已选 SKU 的核价，不保存售价（最多 50 份）。"
        "服务端共享本轮汇率、物流配置与平台佣金合批请求，大幅减少外部 API 次数；各草稿仍独立选仓并生成各自 preview_id，单份缺资料仅记录该项失败不阻断其他草稿。"
        "配合 draft_pricing_apply_batch 一次应用全部成功预览。"),
    permission="pricing.read", side_effect="none", recovery_policy="retry_safe", version="1",
)
def draft_pricing_preview_batch(
    request: DraftPricingBatchPreviewRequest,
    scope: Annotated[DraftPricingCapabilityScope, Injected()],
) -> DraftPricingBatchResult:
    return pricing_batch_summary(price_drafts_batch(request, product_store=scope.products))


@ai_tool(
    name="draft_pricing_apply",
    description=("应用已核验的预览，原子保存逐 SKU × 市场的售价，不重新计算。"
        "必须先调用 draft_pricing_preview，再传入其 preview_id 和相同核价参数；预览有效期十分钟。"
        "多份草稿批量应用请优先使用 draft_pricing_apply_batch。仅在用户要求应用售价或完成核价时使用；参数改变或预览失效须重新预览，不会部分保存。"),
    permission="draft.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="manual", version="5",
)
def draft_pricing_apply(request: DraftPricingRequest, scope: Annotated[DraftPricingCapabilityScope, Injected()],
                        execution: Annotated[AiExecutionContext, Injected()]) -> DraftPricingResult:
    del execution
    return pricing_summary(price_draft(request, product_store=scope.products, apply=True))


@ai_tool(
    name="draft_pricing_apply_batch",
    description=("批量应用多份草稿已核验的预览（最多 50 份），逐草稿原子保存售价并返回各自最新 updated_at，不重新计算。"
        "须先调用 draft_pricing_preview_batch 或 draft_pricing_preview 获取每份草稿的 preview_id，并保持相同核价参数；单份版本冲突或预览失效仅记录该项失败，不影响其他有效草稿保存。"),
    permission="draft.write", side_effect="write", approval_required=False,
    idempotency="required", idempotency_keys=("operation_key",), recovery_policy="manual", version="1",
)
def draft_pricing_apply_batch(
    request: DraftPricingBatchApplyRequest,
    scope: Annotated[DraftPricingCapabilityScope, Injected()],
    execution: Annotated[AiExecutionContext, Injected()],
) -> DraftPricingBatchResult:
    del execution
    return pricing_batch_summary(apply_draft_pricing_batch(request, product_store=scope.products))


_COMPARISON_GUIDE = (
    "同用途可替代规格填相同 comparison_group 和 comparable_unit_label，comparable_units 填实际可比数量。"
    "补充装可在原款上填 pack_multipliers=[2,4]，展开后每稿最多50个候选。同卡用 co_publish_groups 显式含新 ID（如 a_x2），按同卡汇总判断。"
    "market_summaries 按市场、组、单位、币种分行。quantity_count 是可行档数，单档运费高于采购成本见 shipping_above_cost_ids。"
    "quantity_steps 给出相邻档增量，review_smaller 提示复核小档独立用途。extra_price、extra_units、unit_saving_percent 为最低均价档相对最小档的差额。"
)


@ai_tool(
    name="draft_bundle_pricing_simulate",
    description=(
        "在内存副本上对单份草稿的候选方案（已有 SKU、原厂多件装或未创建的虚拟组合 SKU，1～50 个）批量模拟核价。"
        "多份草稿优先改用 draft_bundle_pricing_simulate_batch，共享一次平台佣金合批查询。"
        "复用正式核价引擎并保存只读试算记录（不创建 SKU、不改草稿、不覆盖正式报价、不触发审批）。"
        f"{_COMPARISON_GUIDE}unsubmitted_sku_ids 列出未作为原销售单位提交的已勾选 SKU。"
        "支持传入 target_category_ids 在草稿尚未选类目或对比单品/套装类目时临时指定末级 category_id 查官方佣金（不修改草稿）；"
        "支持 temp_package 临时估算区间（区间跨档时返回上下端点与 ranking_sensitive_candidate_ids）；"
        "计划在 Yandex 同卡保留 2 个及以上 SKU 时，须传入 co_publish_groups 按统一选仓重算，确保与正式核价一致。"
        "结果可通过 business_data_read 读取 draft.bundle_simulations 查看；仅在候选入选后才调用 draft_bundle_sku_save_batch 创建。"
    ),
    permission="pricing.read",
    side_effect="none",
    recovery_policy="retry_safe",
    version="3",
)
def draft_bundle_pricing_simulate(
    request: DraftBundlePricingSimulateRequest,
    scope: Annotated[BundleSimulationCapabilityScope, Injected()],
) -> DraftBundlePricingSimulateResult:
    return simulate_bundle_pricing(
        request,
        product_store=scope.products,
        simulation_store=scope.simulations,
    )


@ai_tool(
    name="draft_bundle_pricing_simulate_batch",
    description=(
        "跨多份草稿（最多 50 份）批量模拟组合方案核价；服务端共享单个 PricingSession 合批查询汇率、物流与官方佣金及统一选仓，大幅减少外部 API 次数。"
        "多份草稿试算优先使用本工具，不要在脚本里循环并发调用单个 draft_bundle_pricing_simulate。"
        f"{_COMPARISON_GUIDE}unsubmitted_sku_count 为本次未单独提交的已选规格数，详情读 unsubmitted_sku_ids。"
        "超大批次按 candidates_omitted、quantity_steps_omitted、co_publish_groups_omitted、summary_omitted 和 detail_hint 续读完整结果。"
        "全部完整明细均已持久化，可通过 business_data_read 读取 draft.bundle_simulations 查看。"
        "单份草稿版本冲突或参数异常仅记录该项失败，不影响其他草稿完成试算与只读记录保存。"
    ),
    permission="pricing.read",
    side_effect="none",
    recovery_policy="retry_safe",
    version="3",
)
def draft_bundle_pricing_simulate_batch(
    request: DraftBundlePricingSimulateBatchRequest,
    scope: Annotated[BundleSimulationCapabilityScope, Injected()],
) -> DraftBundlePricingSimulateBatchResult:
    return simulate_bundle_pricing_batch(
        request,
        product_store=scope.products,
        simulation_store=scope.simulations,
    )


DRAFT_PRICING_AI_CAPABILITIES = (
    draft_pricing_preview,
    draft_pricing_preview_batch,
    draft_bundle_pricing_simulate,
    draft_bundle_pricing_simulate_batch,
    draft_pricing_apply,
    draft_pricing_apply_batch,
)
__all__ = [
    "BundleSimulationCapabilityScope",
    "DraftPricingCapabilityScope",
    "DRAFT_PRICING_AI_CAPABILITIES",
    "draft_bundle_pricing_simulate",
    "draft_bundle_pricing_simulate_batch",
    "draft_pricing_preview",
    "draft_pricing_preview_batch",
    "draft_pricing_apply",
    "draft_pricing_apply_batch",
]
