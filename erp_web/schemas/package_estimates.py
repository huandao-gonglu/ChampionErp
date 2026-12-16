"""草稿包装尺寸与毛重的估算、纠正提议、确认审批与区间试算。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .product_facts import Identity, Measurement

PackageField = Literal["length_cm", "width_cm", "height_cm", "weight_kg"]
OverwriteReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class EstimateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EdgeEstimate(EstimateModel):
    """包装量的区间；边长使用 cm，毛重使用 kg。"""
    low: Measurement
    suggested: Measurement
    high: Measurement

    @model_validator(mode="after")
    def ordered(self):
        if not self.low <= self.suggested <= self.high:
            raise ValueError("建议值必须位于估算上下限之间。")
        return self


class PackageCorrection(EstimateModel):
    overwrite_reasons: dict[PackageField, OverwriteReason] = Field(
        default_factory=dict,
        description="一次提议多个字段时，逐项说明每个已有值的疑点和替换依据。毛重依据须独立于边长。单字段可只填 basis。",
    )


class SkuPackageEstimate(PackageCorrection):
    sku_id: Identity
    sku_name: str = Field(
        default="",
        max_length=500,
        description="可省略；提供时必须与 sku_id 对应的商品规格原名完全一致，不得缩写、翻译或省略材质等差异。仅需用 ID 定位时省略此字段。",
    )
    dimensions: dict[PackageField, EdgeEstimate] = Field(min_length=1, max_length=4)
    basis: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="逐规格说明来源、原始数值/单位、适用范围及包装假设。毛重区分商品/配件/包材的已知值与估算增量；组合说明件数、套叠或并排方式。纠正已有值时说明旧值疑点及新依据。证据可来自有效资料、规格表或已读图片，不以图片读取数量代替证据。"
    )
    allow_overwrite: bool = Field(
        default=False,
        description="默认不覆盖已有有效值；确需纠正普通或组合 SKU 的包装尺寸/毛重时传 true，并在 basis 说明原因。旧值与新建议均进入审批明细。",
    )


class SkuPackageEstimateGroup(PackageCorrection):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = Field(
        description="该组规格的简短中文分组名，如「100只盒装」「儿童款」。"
    )
    sku_ids: list[Identity] = Field(min_length=1, max_length=2000)
    dimensions: dict[PackageField, EdgeEstimate] = Field(min_length=1, max_length=4)
    basis: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="说明来源、原始数值/单位及包装假设，明确为何同一估算适用于本组全部规格；毛重分清已知重量与包材等估算增量，组合说明数量与装箱方式，纠正已有值时说明原因。"
    )
    allow_overwrite: bool = Field(
        default=False,
        description="确需纠正本组已有尺寸或毛重时传 true，并在 basis 说明旧值疑点；旧值与新建议均进入审批明细。",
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
        description="默认按本次估算内容检查全范围：包含边长时覆盖所有已选且缺边长的 SKU，包含毛重时覆盖所有已选且缺毛重的 SKU。仅处理部分规格或纠正局部错误时传 false。",
    )

    @model_validator(mode="after")
    def check_entries(self):
        if not self.groups and not self.estimates:
            raise ValueError("groups 与 estimates 至少提供一项。")
        seen: set[str] = set()
        for group in self.groups:
            for sku_id in group.sku_ids:
                if sku_id in seen:
                    raise ValueError("同一 SKU 的包装建议必须合并。")
                seen.add(sku_id)
        for item in self.estimates:
            if item.sku_id in seen:
                raise ValueError("同一 SKU 的包装建议必须合并。")
            seen.add(item.sku_id)
        return self


class PackageEstimateGroupSummary(EstimateModel):
    label: str
    sku_count: int = Field(ge=1)
    sample_names: list[str] = Field(default_factory=list, max_length=3)
    dimensions: dict[PackageField, EdgeEstimate]
    basis: str


class PackageEstimatesProposeResult(EstimateModel):
    package_warnings: dict[Identity, list[str]] = Field(default_factory=dict)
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


class PackageFreightPreviewRequest(EstimateModel):
    draft_id: Identity
    expected_product_updated_at: Identity
    estimates: list[SkuPackageEstimate] = Field(
        default_factory=list,
        max_length=100,
        description="待试算的包装外尺寸或毛重估算列表；当目标 SKU 同时缺毛重且有可靠估算依据时，应在此一并传入 weight_kg 区间，一次性算出档位判定。",
    )
    sku_ids: list[Identity] = Field(
        default_factory=list,
        max_length=100,
        description="可选：直接试算已由产品本体尺寸派生（origin=derived）或已有估算区间的草稿已选 SKU ID，可单独传入或与 estimates 混传。",
    )
    target_keys: list[Identity] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_preview_scope(self):
        if not self.estimates and not self.sku_ids:
            raise ValueError("estimates 与 sku_ids 至少提供一项。")
        if len({item.sku_id for item in self.estimates}) != len(self.estimates):
            raise ValueError("同一 SKU 的边长建议必须合并。")
        if len(set(self.sku_ids)) != len(self.sku_ids):
            raise ValueError("sku_ids 不能包含重复项。")
        return self


class FreightSample(EstimateModel):
    sku_id: str
    market: str
    route: str
    warehouse: str
    group: str = ""
    price_band: str = ""
    amount: float
    currency: str


class FreightScenario(EstimateModel):
    endpoint: Literal["low", "high"]
    quote_count: int
    quotes: list[FreightSample] = Field(max_length=40)
    error_count: int
    errors: list[str] = Field(max_length=20)


class PackageTierVerdict(EstimateModel):
    sku_id: str
    market: str
    price_band: str = ""
    verdict: Literal["locked", "crosses", "route_changed", "amount_changed", "unavailable"]
    low_route: str = ""
    high_route: str = ""
    low_warehouse: str = ""
    high_warehouse: str = ""
    low_amount: float | None = None
    high_amount: float | None = None
    currency: str = ""
    reason: str = ""


class PackageFreightPreview(EstimateModel):
    package_warnings: dict[Identity, list[str]] = Field(default_factory=dict)
    basis: str = (
        "按包装条件比较本地基础运费。Yandex 取表内最低费，轻小件须另验货值。Ozon 分货值区间展示，不含电子服务费。"
        "未核验货值、店铺渠道和发布仓，实际可用渠道、售价和运费以正式核价为准。"
    )
    tariff_versions: dict[str, str] = Field(default_factory=dict)
    yandex_extra_small_checks: dict[str, str] = Field(default_factory=dict)
    tier_verdicts: list[PackageTierVerdict] = Field(default_factory=list)
    scenarios: list[FreightScenario]
