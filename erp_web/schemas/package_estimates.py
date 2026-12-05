"""草稿中缺失包装边长的估算提议、确认审批与试算结果。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .product_facts import Identity, Measurement

Edge = Literal["length_cm", "width_cm", "height_cm"]


class EstimateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EdgeEstimate(EstimateModel):
    low: Measurement
    suggested: Measurement
    high: Measurement

    @model_validator(mode="after")
    def ordered(self):
        if not self.low <= self.suggested <= self.high:
            raise ValueError("建议值必须位于估算上下限之间。")
        return self


class SkuPackageEstimate(EstimateModel):
    sku_id: Identity
    sku_name: str = Field(
        default="",
        max_length=500,
        description="可省略；提供时必须与 sku_id 对应的商品规格原名完全一致，不得缩写、翻译或省略材质等差异。仅需用 ID 定位时省略此字段。",
    )
    dimensions: dict[Edge, EdgeEstimate] = Field(min_length=1, max_length=3)
    basis: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="写明此规格的资料来源、读到的数值及从商品到装箱外尺寸的假设（组合 SKU 须写明可叠放/嵌套或并排装箱逻辑）。"
    )
    allow_overwrite: bool = Field(
        default=False,
        description="仅组合 SKU 支持传 true 以重估并覆盖已有外箱边长；普通单品 SKU 始终保留已有正数边长。",
    )


class SkuPackageEstimateGroup(EstimateModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = Field(
        description="该组规格的简短中文分组名，如「100只盒装」「儿童款」。"
    )
    sku_ids: list[Identity] = Field(min_length=1, max_length=2000)
    dimensions: dict[Edge, EdgeEstimate] = Field(min_length=1, max_length=3)
    basis: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="写明该组规格的资料来源、读到的数值及从商品到装箱外尺寸的假设（组合 SKU 须写明叠放/并排装箱逻辑）。"
    )
    allow_overwrite: bool = Field(
        default=False,
        description="仅组合 SKU 分组支持传 true 以覆盖已有外箱边长。",
    )

    @model_validator(mode="after")
    def unique_group_skus(self):
        if len(set(self.sku_ids)) != len(self.sku_ids):
            raise ValueError("同一分组内不能包含重复 SKU ID。")
        return self


class PackageEstimatesProposeRequest(EstimateModel):
    draft_id: Identity
    expected_product_updated_at: Identity
    groups: list[SkuPackageEstimateGroup] = Field(default_factory=list, max_length=200)
    estimates: list[SkuPackageEstimate] = Field(default_factory=list, max_length=2000)
    require_full_coverage: bool = Field(
        default=True,
        description="默认校验覆盖当前草稿所有已选且缺边长的 SKU；仅补充部分规格时显式传 false。",
    )

    @model_validator(mode="after")
    def check_entries(self):
        if not self.groups and not self.estimates:
            raise ValueError("groups 与 estimates 至少提供一项。")
        seen: set[str] = set()
        for group in self.groups:
            for sku_id in group.sku_ids:
                if sku_id in seen:
                    raise ValueError("同一 SKU 的边长建议必须合并。")
                seen.add(sku_id)
        for item in self.estimates:
            if item.sku_id in seen:
                raise ValueError("同一 SKU 的边长建议必须合并。")
            seen.add(item.sku_id)
        return self


class PackageEstimateGroupSummary(EstimateModel):
    label: str
    sku_count: int = Field(ge=1)
    sample_names: list[str] = Field(default_factory=list, max_length=3)
    dimensions: dict[Edge, EdgeEstimate]
    basis: str


class PackageEstimatesProposeResult(EstimateModel):
    proposal_id: Identity
    draft_id: Identity
    product_id: Identity
    expected_product_updated_at: Identity
    sku_count: int = Field(ge=1)
    group_count: int = Field(ge=1)
    groups: list[PackageEstimateGroupSummary]


class PackageEstimatesConfirmRequest(EstimateModel):
    proposal_id: Identity = Field(
        description="由 draft_package_estimates_propose 生成的短期提议 ID；审批通过后服务端自动逐 SKU 写入。"
    )


class PackageEstimatesRequest(EstimateModel):
    draft_id: Identity
    expected_product_updated_at: Identity
    estimates: list[SkuPackageEstimate] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_skus(self):
        if len({item.sku_id for item in self.estimates}) != len(self.estimates):
            raise ValueError("同一 SKU 的边长建议必须合并。")
        return self


class PackageFreightPreviewRequest(PackageEstimatesRequest):
    target_keys: list[Identity] = Field(default_factory=list, max_length=20)


class FreightSample(EstimateModel):
    sku_id: str
    market: str
    route: str
    warehouse: str
    amount: float
    currency: str


class FreightScenario(EstimateModel):
    endpoint: Literal["low", "high"]
    quote_count: int
    quotes: list[FreightSample] = Field(max_length=40)
    error_count: int
    errors: list[str] = Field(max_length=20)


class PackageFreightPreview(EstimateModel):
    yandex_extra_small_checks: dict[str, str] = Field(default_factory=dict)
    scenarios: list[FreightScenario]
