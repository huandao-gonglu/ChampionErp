"""组合方案批量模拟核价契约（只读试算，不修改商品、草稿或正式报价）。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from erp_web.schemas.draft_pricing import PricingCommonPatch, PricingTargetPatch
from erp_web.schemas.package_estimates import EdgeEstimate
from erp_web.schemas.product import PackageMode, PackagingProfile
from erp_web.schemas.product_facts import BundleComponentInput

TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True)]
PackageSource = Literal[
    "product_measured",
    "product_estimate",
    "derived_from_body",
    "child_package_reference",
    "temp_estimate",
    "missing",
]


class TempPackageRangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    length_cm: EdgeEstimate
    width_cm: EdgeEstimate
    height_cm: EdgeEstimate
    weight_kg: EdgeEstimate | None = None
    packaging_profile: PackagingProfile | None = None
    package_mode: PackageMode | None = None
    basis: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=600)]


class BundleSimulationCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]
    name: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    sku_id: Annotated[TrimmedText, StringConstraints(max_length=160)] | None = None
    bundle_components: tuple[BundleComponentInput, ...] = ()
    comparable_units: float | None = Field(
        default=None,
        gt=0,
        le=100_000,
        description="实际可比单位数（如每包10张×3包传30，互补功能套装按完整套数传1）；留空取组合总件数或1。",
    )
    comparable_unit_label: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=32)] = "件"
    comparison_group: Annotated[TrimmedText, StringConstraints(max_length=80)] = Field(
        default="",
        description="能相互替代的购买方案用同一组名（如透明25mm）。不同用途、适配或规格分组，独立于同卡选仓。",
    )
    temp_package: TempPackageRangeInput | None = None
    pack_multipliers: tuple[Annotated[int, Field(ge=2, le=1000, strict=True)], ...] = Field(
        default=(), max_length=49,
        description="同款补充装的额外试算倍数，如 [2,4]。仅限非组合 sku_id，必须指定 comparison_group。"
                    "生成候选 ID 如 a_x2，同卡请显式列入。各档独立推算包装，不沿用单件临时尺寸。",
    )

    def pack_id(self, multiplier: int) -> str:
        return f"{self.candidate_id}_x{multiplier}"

    @model_validator(mode="after")
    def validate_source(self) -> "BundleSimulationCandidateInput":
        has_sku = bool(self.sku_id)
        has_bundle = bool(self.bundle_components)
        if has_sku == has_bundle:
            raise ValueError("每个候选必须且只能指定 sku_id 或 bundle_components 之一。")
        if self.pack_multipliers:
            if not has_sku or not self.comparison_group:
                raise ValueError("同款倍数试算须指定 sku_id 和 comparison_group，不能嵌套组合。")
            for multiple in self.pack_multipliers:
                if len(self.pack_id(multiple)) > 80 or (self.comparable_units or 1) * multiple > 100_000:
                    raise ValueError("展开同款倍数后候选 ID 超过 80 字符或可比数量超过 100000。")
        if has_bundle:
            ids = [comp.sku_id for comp in self.bundle_components]
            if len(set(ids)) != len(ids):
                raise ValueError("组合候选不能重复包含同一子 SKU。")
            if sum(comp.quantity for comp in self.bundle_components) < 2:
                raise ValueError("虚拟组合候选总件数至少为 2 件。")
        return self


class BundleSimulationCoPublishGroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]
    name: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    candidate_ids: Annotated[list[Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]], Field(min_length=2, max_length=50)]

    @model_validator(mode="after")
    def validate_unique_members(self) -> "BundleSimulationCoPublishGroupInput":
        if len(set(self.candidate_ids)) != len(self.candidate_ids):
            raise ValueError("co_publish_groups 组内 candidate_ids 不得重复。")
        return self


class DraftBundlePricingSimulateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    expected_product_updated_at: Annotated[TrimmedText, StringConstraints(max_length=64)] = ""
    expected_draft_updated_at: Annotated[TrimmedText, StringConstraints(max_length=64)] = ""
    target_keys: list[Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=8
    )
    common: PricingCommonPatch = Field(default_factory=PricingCommonPatch)
    targets: dict[str, PricingTargetPatch] = Field(default_factory=dict, max_length=8)
    target_category_ids: dict[str, Annotated[TrimmedText, StringConstraints(min_length=1, max_length=64)]] = Field(
        default_factory=dict,
        max_length=8,
        description="只读试算临时类目覆盖（键为 platform:site），用于草稿尚未选类目或对比单品/套装类目时获取官方佣金，不修改草稿。",
    )
    candidates: Annotated[list[BundleSimulationCandidateInput], Field(min_length=1, max_length=50)]
    co_publish_groups: list[BundleSimulationCoPublishGroupInput] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_unique_candidates(self) -> "DraftBundlePricingSimulateRequest":
        ids = [item.candidate_id for item in self.candidates]
        ids.extend(item.pack_id(n) for item in self.candidates for n in item.pack_multipliers)
        if len(ids) > 50:
            raise ValueError("展开倍数后每份草稿最多试算 50 个候选，请按可比组分批。")
        if len(set(ids)) != len(ids):
            raise ValueError("candidate_id 不得重复，请检查候选 ID 和同款倍数。")
        known = set(ids)
        group_ids = [group.group_id for group in self.co_publish_groups]
        if len(set(group_ids)) != len(group_ids):
            raise ValueError("co_publish_groups 的 group_id 不得重复。")
        for group in self.co_publish_groups:
            missing = [cid for cid in group.candidate_ids if cid not in known]
            if missing:
                raise ValueError(f"co_publish_groups[{group.group_id}] 包含未知 candidate_id：{', '.join(missing)}")
        return self


class BundleSimulationComponentView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sku_id: str
    name: str
    quantity: int


class BundleSimulationQuoteResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_key: str
    feasible: bool
    excluded_reason: str = ""
    currency: str = ""
    total_price: float | None = None
    unit_price: float | None = None
    order_profit_cny: float | None = None
    unit_profit_cny: float | None = None
    margin_percent: float | None = None
    shipping_cost_cny: float | None = None
    platform_fees_cny: float | None = None
    shipping_route: str = ""
    warehouse_id: str = ""
    eligible_warehouse_ids: list[str] = Field(default_factory=list)
    crosses_tier: bool = False
    estimate_needs_review: bool = False
    low_endpoint_unit_price: float | None = None
    low_endpoint_unit_profit_cny: float | None = None
    low_endpoint_shipping_cost_cny: float | None = None
    low_endpoint_route: str = ""
    low_endpoint_warehouse_id: str = ""
    estimate_check_status: str = ""
    estimate_check_reason: str = ""
    is_loss: bool = False


class BundleSimulationCandidateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    name: str
    source_sku_id: str = ""
    is_bundle: bool = False
    total_units: int = 1
    comparable_units: float = 1.0
    comparable_unit_label: str = "件"
    comparison_group: str = ""
    components: list[BundleSimulationComponentView] = Field(default_factory=list)
    available_stock: int | None = None
    cost_cny: float | None = None
    package_source: PackageSource = "missing"
    package_basis: str = ""
    high_package: dict[str, str] = Field(default_factory=dict)
    low_package: dict[str, str] = Field(default_factory=dict)
    feasible: bool = True
    excluded_reason: str = ""
    quotes: list[BundleSimulationQuoteResult] = Field(default_factory=list)


class BundleQuantityStep(BaseModel):
    """相邻可购档的实际增量，同一数量只取总价最低的可行候选。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    smaller_id: str
    larger_id: str
    extra_price: float
    extra_units: float
    price_increase_percent: float
    unit_saving_percent: float
    review_smaller: bool


class BundleSimulationMarketSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_key: str
    comparison_group: str = ""
    comparable_unit_label: str = ""
    currency: str = ""
    quantity_count: int = 0
    quantity_steps: list[BundleQuantityStep] = Field(default_factory=list, exclude_if=lambda steps: not steps)
    shipping_above_cost_ids: list[str] = Field(default_factory=list, exclude_if=lambda ids: not ids)
    baseline_candidate_id: str = ""
    extra_price: float | None = None
    extra_units: float | None = None
    unit_saving_percent: float | None = None
    feasible_count: int = 0
    excluded_count: int = 0
    lowest_unit_price_candidate_id: str = ""
    lowest_unit_price: float | None = None
    highest_unit_profit_candidate_id: str = ""
    highest_unit_profit_cny: float | None = None
    ranking_sensitive_candidate_ids: list[str] = Field(default_factory=list)
    common_yandex_warehouse_for_feasible: str = ""


class BundleSimulationDisplacedSku(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    preferred_warehouse_id: str
    preferred_amount_cny: float | None = None
    selected_amount_cny: float | None = None
    delta_cny: float | None = None


class BundleSimulationCoPublishCandidateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    name: str
    feasible: bool
    excluded_reason: str = ""
    quotes: list[BundleSimulationQuoteResult] = Field(default_factory=list)


class BundleSimulationCoPublishGroupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    name: str = ""
    candidate_ids: list[str]
    feasible: bool = True
    excluded_reason: str = ""
    yandex_warehouse_id: str = ""
    displaced_skus: list[BundleSimulationDisplacedSku] = Field(default_factory=list)
    market_summaries: list[BundleSimulationMarketSummary] = Field(default_factory=list)
    candidates: list[BundleSimulationCoPublishCandidateResult] = Field(default_factory=list)


class DraftBundlePricingSimulateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    simulation_id: str
    draft_id: str
    product_id: str
    product_updated_at: str
    draft_updated_at: str
    created_at: str
    target_keys: list[str]
    target_category_ids: dict[str, str] = Field(default_factory=dict)
    candidate_count: int
    selected_sku_count: int | None = None
    unsubmitted_sku_ids: list[str] = Field(default_factory=list)
    feasible_count: int
    excluded_count: int
    market_summaries: list[BundleSimulationMarketSummary]
    candidates: list[BundleSimulationCandidateResult]
    co_publish_groups: list[BundleSimulationCoPublishGroupResult] = Field(default_factory=list)


class DraftBundlePricingSimulateBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: Annotated[list[DraftBundlePricingSimulateRequest], Field(min_length=1, max_length=50)]

    @model_validator(mode="after")
    def validate_unique_drafts(self) -> "DraftBundlePricingSimulateBatchRequest":
        draft_ids = [item.draft_id for item in self.items]
        if len(set(draft_ids)) != len(draft_ids):
            raise ValueError("批量试算 items 中的 draft_id 不得重复。")
        return self


class BundleSimulationBatchQuoteResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target_key: str
    feasible: bool
    excluded_reason: str = ""
    currency: str = ""
    total_price: float | None = None
    unit_price: float | None = None
    order_profit_cny: float | None = None
    unit_profit_cny: float | None = None
    margin_percent: float | None = None
    shipping_cost_cny: float | None = None
    warehouse_id: str = ""
    crosses_tier: bool = False
    estimate_needs_review: bool = False
    low_endpoint_unit_price: float | None = None
    low_endpoint_unit_profit_cny: float | None = None
    is_loss: bool = False


class BundleSimulationBatchCandidateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    name: str
    source_sku_id: str = ""
    is_bundle: bool = False
    total_units: int = 1
    comparable_units: float = 1.0
    comparable_unit_label: str = "件"
    comparison_group: str = ""
    available_stock: int | None = None
    cost_cny: float | None = None
    package_source: PackageSource = "missing"
    feasible: bool = True
    excluded_reason: str = ""
    quotes: list[BundleSimulationBatchQuoteResult] = Field(default_factory=list)


class BundleSimulationBatchCoPublishGroupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_id: str
    name: str = ""
    candidate_ids: list[str]
    feasible: bool = True
    excluded_reason: str = ""
    yandex_warehouse_id: str = ""
    displaced_skus: list[BundleSimulationDisplacedSku] = Field(default_factory=list)
    market_summaries: list[BundleSimulationMarketSummary] = Field(default_factory=list)


class DraftBundlePricingSimulateBatchDraftResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    simulation_id: str
    draft_id: str
    product_id: str
    product_updated_at: str
    draft_updated_at: str
    created_at: str
    target_keys: list[str]
    target_category_ids: dict[str, str] = Field(default_factory=dict)
    candidate_count: int
    selected_sku_count: int | None = None
    unsubmitted_sku_count: int | None = None
    feasible_count: int
    excluded_count: int
    market_summaries: list[BundleSimulationMarketSummary]
    candidates: list[BundleSimulationBatchCandidateResult] = Field(default_factory=list)
    co_publish_groups: list[BundleSimulationBatchCoPublishGroupResult] = Field(default_factory=list)
    candidates_omitted: bool = False
    co_publish_groups_omitted: bool = False
    quantity_steps_omitted: bool = Field(default=False, exclude_if=lambda value: not value)
    summary_omitted: bool = False


class DraftBundlePricingSimulateBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    ok: bool
    result: DraftBundlePricingSimulateBatchDraftResult | None = None
    error_code: Annotated[TrimmedText, StringConstraints(max_length=120)] = ""
    error: Annotated[TrimmedText, StringConstraints(max_length=1000)] = ""


class DraftBundlePricingSimulateBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int = Field(ge=0)
    succeeded_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    detail_hint: str = ""
    items: list[DraftBundlePricingSimulateBatchItem] = Field(default_factory=list)


__all__ = [
    "BundleQuantityStep",
    "BundleSimulationBatchCandidateResult",
    "BundleSimulationBatchCoPublishGroupResult",
    "BundleSimulationBatchQuoteResult",
    "BundleSimulationCandidateInput",
    "BundleSimulationCandidateResult",
    "BundleSimulationCoPublishCandidateResult",
    "BundleSimulationCoPublishGroupInput",
    "BundleSimulationCoPublishGroupResult",
    "BundleSimulationComponentView",
    "BundleSimulationDisplacedSku",
    "BundleSimulationMarketSummary",
    "BundleSimulationQuoteResult",
    "DraftBundlePricingSimulateBatchDraftResult",
    "DraftBundlePricingSimulateBatchItem",
    "DraftBundlePricingSimulateBatchRequest",
    "DraftBundlePricingSimulateBatchResult",
    "DraftBundlePricingSimulateRequest",
    "DraftBundlePricingSimulateResult",
    "PackageSource",
    "TempPackageRangeInput",
]
