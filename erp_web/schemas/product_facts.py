"""商品 SKU 资料局部写入，字段缺省时保持原值。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .product import PackageMode, PackagingProfile

Identity = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Measurement = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]


class PackageDimensionsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    length_cm: Measurement | None = None
    width_cm: Measurement | None = None
    height_cm: Measurement | None = None
    weight_kg: Measurement | None = None

    @model_validator(mode="after")
    def check_fields(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("至少提供一个有效尺寸或重量字段，不接受空值。")
        return self


class ProductDimensionsPatch(PackageDimensionsPatch):
    diameter_cm: Measurement | None = None
    thickness_cm: Measurement | None = None
    depth_cm: Measurement | None = None


class DimensionSource(BaseModel):
    """本次提交的本体字段共用的依据。未提交的字段保留原来源。"""
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["image", "ocr", "group", "reference"]
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", description="ocr 必填本款原图内容摘要。")
    asset_id: Identity | None = Field(default=None, description="image 填精读的本款原图或适用的商品规格图 ID，ocr 仅限本款绑定原图。")
    source_sku_id: Identity | None = Field(default=None, description="group 必填直接识别的同规格代表 SKU ID。")

    @model_validator(mode="after")
    def check_source(self):
        if ((self.kind in ("image", "ocr")) != bool(self.asset_id)
                or (self.kind == "ocr") != bool(self.sha256)
                or (self.kind == "group") != bool(self.source_sku_id)):
            raise ValueError("image 只填 asset_id，ocr 填 asset_id 和 sha256，group 只填 source_sku_id，reference 仅用于独立的规格资料。")
        return self


class ProductSkuFactsChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: Identity
    cost_cny: Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)] | None = None
    product_dimensions: ProductDimensionsPatch | None = None
    dimension_source: DimensionSource | None = None
    product_dimension_basis: Annotated[str, Field(max_length=500)] | None = None
    packaging_profile: PackagingProfile | None = Field(
        default=None, description="按本款实际售卖内容选择包材模板，auto 默认普通纸箱。"
    )
    package_mode: PackageMode | None = Field(
        default=None, description="derived 按本体推算，independent 独立估算三边、仍推算毛重，manual 不按模板推算。"
    )
    rigid_capacity_ml: Measurement | None = Field(
        default=None, description="仅填已确认本款发货时不可压缩的容器总容量（mL），不可套用主商品或适配容量。传 null 清除。"
    )
    package_dimensions: PackageDimensionsPatch | None = None
    package_image_asset_id: Identity | None = Field(
        default=None, description="采用精读原图 SKU_PACKAGE 标注的整组单件包装三边，仅填图片 ID。保留申报来源，不改毛重。",
    )
    name: str | None = None
    options: dict[str, str] | None = None
    barcode: str | None = None
    supplier_stock: Annotated[int, Field(ge=0, strict=True)] | None = None
    battery: bool | None = None
    liquid: bool | None = None

    @model_validator(mode="after")
    def check_fields(self):
        fields = self.model_fields_set - {"sku_id"}
        if not fields or any(getattr(self, key) is None for key in fields - {"rigid_capacity_ml"}):
            raise ValueError("至少提供一个要修改的资料字段，仅刚性容量可用 null 清除。")
        if self.dimension_source and self.dimension_source.kind == "ocr" and self.package_dimensions:
            raise ValueError("本款原图 OCR 仅用于本体字段，实测发货包装请另行提交。")
        if self.package_image_asset_id and self.package_dimensions and self.package_dimensions.model_fields_set - {"weight_kg"}:
            raise ValueError("按原图填写包装三边时只传 package_image_asset_id，不同时手填边长。")
        if self.dimension_source and (not self.product_dimensions or not (self.product_dimension_basis or "").strip()):
            raise ValueError("指定本体来源时须同时提供 product_dimensions 和非空的 product_dimension_basis。")
        return self


class ProductSkuFactsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: Identity
    expected_updated_at: Identity
    changes: list[ProductSkuFactsChange] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def check_unique(self):
        if len({row.sku_id for row in self.changes}) != len(self.changes):
            raise ValueError("同一 SKU 的修改必须合并，不能重复提交。")
        return self


class DerivedEdgeRange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    low: Measurement
    suggested: Measurement
    high: Measurement


class DerivedSkuPackageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    packaging_profile: PackagingProfile = "auto"
    package_mode: PackageMode = "derived"
    dimensions: dict[str, DerivedEdgeRange] = Field(default_factory=dict)


class ProductSkuFactsUpdateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: Identity
    updated_at: Identity
    changed_count: int = Field(ge=0)
    sku_ids: list[Identity]
    derived_packages: dict[Identity, DerivedSkuPackageSummary] = Field(default_factory=dict)
    labeled_packages: dict[Identity, dict[str, float]] = Field(default_factory=dict)
    package_warnings: dict[Identity, list[str]] = Field(default_factory=dict)


class BundleComponentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: Identity
    quantity: Annotated[int, Field(ge=1, le=1000, strict=True)]


class BundleSkuSaveItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: str = Field(default="", max_length=160)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    options: dict[str, str] = Field(default_factory=dict)
    bundle_components: list[BundleComponentInput] = Field(min_length=1, max_length=20)
    weight_kg: Measurement | None = None
    weight_override: bool = False
    package_dimensions: PackageDimensionsPatch | None = None
    barcode: str | None = Field(default=None, max_length=128)
    image_asset_id: str | None = Field(default=None, max_length=160)
    active: bool = True
    selected: bool = True
    stock: Annotated[int, Field(ge=0, strict=True)] | None = None

    @model_validator(mode="after")
    def validate_bundle(self):
        ids = [item.sku_id for item in self.bundle_components]
        if len(set(ids)) != len(ids):
            raise ValueError("组合 SKU 不能重复包含同一子 SKU。")
        if sum(item.quantity for item in self.bundle_components) < 2:
            raise ValueError("组合 SKU 总件数至少为 2 件（多件装或 2 个以上子 SKU 组合）。")
        if self.weight_override and self.weight_kg is None and (
            self.package_dimensions is None or self.package_dimensions.weight_kg is None
        ):
            raise ValueError("手动微调重量时必须提供大于 0 的重量（kg）。")
        return self


class DraftBundleSkuSaveRequest(BundleSkuSaveItem):
    draft_id: Identity
    expected_product_updated_at: Identity
    expected_draft_updated_at: Identity


class DraftBundleSkuBatchSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: Identity
    expected_product_updated_at: Identity
    expected_draft_updated_at: Identity
    items: list[BundleSkuSaveItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_unique_targets(self):
        edit_ids = [item.sku_id.strip() for item in self.items if item.sku_id.strip()]
        if len(set(edit_ids)) != len(edit_ids):
            raise ValueError("同一批次不能重复修改同一组合 SKU。")
        return self


class DraftBundleSkuSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: Identity
    draft_id: Identity
    sku_id: Identity
    sku: str
    product_updated_at: Identity
    draft_updated_at: Identity
    cost_cny: str
    weight_kg: str
    total_units: int = Field(ge=2)
    created: bool
    reused: bool = False
    dimensions_cleared: bool
    pricing_invalidated: bool
    active: bool
    selected: bool
    copy_invalidated: bool = False
    copy_coverage_summary: str = ""
    invalidated_items: tuple[str, ...] = ()


class DraftBundleSkuBatchItemResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: Identity
    sku: str
    name: str
    cost_cny: str
    weight_kg: str
    total_units: int = Field(ge=2)
    created: bool
    reused: bool = False
    dimensions_cleared: bool
    pricing_invalidated: bool
    active: bool
    selected: bool


class DraftBundleSkuBatchSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: Identity
    draft_id: Identity
    product_updated_at: Identity
    draft_updated_at: Identity
    saved_count: int = Field(ge=1)
    created_count: int = Field(ge=0)
    updated_count: int = Field(ge=0)
    items: list[DraftBundleSkuBatchItemResult]
    copy_invalidated: bool = False
    copy_coverage_summary: str = ""
    invalidated_items: tuple[str, ...] = ()


class DraftBundleSkuDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: Identity
    expected_product_updated_at: Identity
    expected_draft_updated_at: Identity
    sku_ids: Annotated[
        tuple[Identity, ...],
        Field(min_length=1, max_length=100),
    ]

    @model_validator(mode="after")
    def validate_unique_skus(self):
        if len(set(self.sku_ids)) != len(self.sku_ids):
            raise ValueError("sku_ids 不得重复。")
        return self


class DraftBundleSkuDeleteResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: Identity
    draft_id: Identity
    deleted_count: int = Field(ge=1)
    deleted_sku_ids: tuple[str, ...]
    product_updated_at: Identity
    draft_updated_at: Identity
