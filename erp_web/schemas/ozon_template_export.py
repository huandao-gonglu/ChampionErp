"""在线商品的离线 Ozon 模板导出契约，不参与平台发布或商品持久化。"""
from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator


class OzonExportPricing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["yandex", "recalculate"] = "yandex"
    target_margin_percent: str = Field(default="0", max_length=32)
    commission_percent: str = Field(default="", max_length=32)
    commission_bands_percent: list[str] | None = Field(default=None, min_length=3, max_length=3)
    vat_mode: Literal["auto", "ru_22", "excluded"] = "auto"
    ozon_shop: str = Field(default="", max_length=120)
    domestic_freight_cny: str = Field(default="", max_length=32)
    packaging_cost_cny: str = Field(default="", max_length=32)
    other_cost_cny: str = Field(default="", max_length=32)
    payment_fee_percent: str = Field(default="", max_length=32)
    other_fee_percent: str = Field(default="", max_length=32)
    return_rate_percent: str = Field(default="", max_length=32)
    rub_cny_rate: str = Field(default="", max_length=32)


class OzonExportOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    template_fields: dict[str, str] = Field(default_factory=dict)
    title: str | None = Field(default=None, max_length=500)
    price: str | None = Field(default=None, max_length=64)
    cost_cny: str | None = Field(default=None, max_length=64)
    brand: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    barcode: str | None = Field(default=None, max_length=255)
    weight_g: str | None = Field(default=None, max_length=64)
    width_mm: str | None = Field(default=None, max_length=64)
    height_mm: str | None = Field(default=None, max_length=64)
    length_mm: str | None = Field(default=None, max_length=64)


class OzonExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account_id: str = Field(min_length=1, max_length=255)
    listing_ids: list[str] = Field(min_length=1, max_length=1000)
    template_name: str = Field(min_length=1, max_length=255)
    template_base64: str = Field(min_length=1, max_length=4 * 1024 * 1024)
    overrides: dict[str, OzonExportOverride] = Field(default_factory=dict)
    pricing: OzonExportPricing = Field(default_factory=OzonExportPricing)
    preview_fingerprint: str = Field(default="", max_length=64)

    @field_validator("listing_ids")
    @classmethod
    def unique_ids(cls, ids: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 128 for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("请选择有效且不重复的商品")
        return ids


class OzonExportAiFillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account_id: str = Field(min_length=1, max_length=255)
    listing_ids: list[str] = Field(min_length=1, max_length=200)
    template_name: str = Field(min_length=1, max_length=255)
    template_base64: str = Field(min_length=1, max_length=4 * 1024 * 1024)
    overrides: dict[str, OzonExportOverride] = Field(default_factory=dict)
    overwrite_existing: bool = False

    @field_validator("listing_ids")
    @classmethod
    def unique_ids(cls, ids: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 128 for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("请选择有效且不重复的商品")
        return ids


class OzonExportTemplateAttribute(TypedDict):
    column: str
    attr_id: str
    name: str
    value_type: str
    required: bool
    is_collection: bool
    max_value_count: int
    options: list[str]
    options_total: int
    ai_fillable: bool
    description: str


class OzonExportTemplate(TypedDict):
    category: str
    category_id: str
    currency: str
    required_fields: list[str]
    extra_fields: dict[str, str]
    type_options: list[str]
    type_ids: NotRequired[dict[str, str]]
    attributes: list[OzonExportTemplateAttribute]


class OzonExportRowPricing(TypedDict):
    mode: Literal["yandex", "recalculate"]
    status: Literal["yandex", "calculated", "manual", "error"]
    source_price_cny: str
    cost_cny: str
    cost_source: Literal["local", "sku", "override", "missing", ""]
    domestic_freight_cny: str
    packaging_cost_cny: str
    other_cost_cny: str
    shipping_cny: str
    ogl_group: str
    billable_weight_g: str
    volume_weight_g: str
    break_even_cny: str
    import_vat_cny: str
    commission_band_rub: str
    electronic_fee_cny: str
    return_loss_cny: str
    commission_percent: str
    commission_cny: str
    commission_source: Literal["official", "shop", "manual", "missing", ""]
    commission_detail: NotRequired[str]
    official_commission_percent: NotRequired[str]
    payment_fee_cny: str
    other_fee_cny: str
    total_cost_cny: str
    profit_cny: str
    margin_percent: str
    is_loss: bool
    error: str


class OzonExportRow(TypedDict):
    listing_id: str
    seller_sku: str
    version: str
    title_before: str
    title_changed: bool
    fields: dict[str, str]
    field_sources: dict[str, Literal["rule", "override", "template"]]
    errors: list[str]
    warnings: list[str]
    pricing: OzonExportRowPricing


class OzonExportSummary(TypedDict):
    total: int
    ready: int
    missing: int
    barcode_missing: int
    title_changed: int


class OzonExportPricingSummary(TypedDict):
    mode: Literal["yandex", "recalculate"]
    import_vat_percent: str
    target_margin_percent: str
    commission_mode: Literal["auto", "manual"]
    commission_percent: str
    commission_status: Literal["unused", "official", "manual", "manual_required"]
    commission_message: str
    rub_cny_rate: str
    ogl_tariff_version: str
    default_payment_fee_percent: str
    default_other_fee_percent: str
    default_return_rate_percent: str
    matched_local_cost: int
    missing_local_cost: int
    loss_count: int
    commission_version: NotRequired[str]
    commission_effective_from: NotRequired[str]
    commission_revision: NotRequired[int]
    commission_origin: NotRequired[str]
    commission_shops: NotRequired[list[str]]


class OzonCommissionQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    q: str = Field(default="", max_length=200)
    category_id: str = Field(default="", max_length=128)
    type_id: str = Field(default="", max_length=128)
    shop: str = Field(default="", max_length=120)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class OzonCommissionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    action: Literal["refresh", "import", "map", "unmap", "correct", "remove", "recommend"]
    revision: int = Field(ge=0)
    xlsx_base64: str = Field(default="", max_length=12 * 1024 * 1024)
    category_id: str = Field(default="", max_length=128)
    type_id: str = Field(default="", max_length=128)
    type_name: str = Field(default="", max_length=256)
    candidate_id: str = Field(default="", max_length=64)
    shop: str = Field(default="", max_length=120)
    brand: str = Field(default="", max_length=255)
    band: str = Field(default="", max_length=80)
    percent: str = Field(default="", max_length=16)
    valid_from: str = Field(default="", max_length=10)
    valid_until: str = Field(default="", max_length=10)
    evidence: str = Field(default="", max_length=300)
    title: str = Field(default="", max_length=500)


class OzonCommissionCandidate(TypedDict):
    id: str
    name_ru: str
    name_zh: str
    name_en: str
    category_ru: str
    category_zh: str
    category_en: str
    rates: list[str]


class OzonCommissionRule(TypedDict):
    shop: str
    category_id: str
    type_id: str
    brand: str
    band: str
    percent: str
    valid_from: str
    valid_until: str
    evidence: str


class OzonCommissionView(TypedDict):
    ok: bool
    revision: int
    version: str
    effective_from: str
    origin: str
    imported_at: str
    bands: list[str]
    items: list[OzonCommissionCandidate]
    total: int
    mapping: str
    corrections: list[OzonCommissionRule]
    shops: list[str]


class OzonExportPreview(TypedDict):
    ok: bool
    template: OzonExportTemplate
    rows: list[OzonExportRow]
    summary: OzonExportSummary
    pricing: OzonExportPricingSummary
    preview_fingerprint: str


class OzonExportAiFillRow(TypedDict):
    listing_id: str
    seller_sku: str
    template_fields: dict[str, str]
    filled_count: int
    skipped_invalid: list[str]


class OzonExportAiFillResponse(TypedDict):
    ok: bool
    model_name: str
    groups_processed: int
    total_filled: int
    rows: list[OzonExportAiFillRow]
    warnings: list[str]


class OzonExportDownload(TypedDict):
    ok: bool
    filename: str
    file_base64: str


__all__ = [
    "OzonCommissionQuery", "OzonCommissionCommand", "OzonCommissionCandidate",
    "OzonCommissionRule", "OzonCommissionView",
    "OzonExportPricing",
    "OzonExportRequest",
    "OzonExportAiFillRequest",
    "OzonExportOverride",
    "OzonExportTemplateAttribute",
    "OzonExportTemplate",
    "OzonExportRowPricing",
    "OzonExportRow",
    "OzonExportSummary",
    "OzonExportPricingSummary",
    "OzonExportPreview",
    "OzonExportAiFillRow",
    "OzonExportAiFillResponse",
    "OzonExportDownload",
]
