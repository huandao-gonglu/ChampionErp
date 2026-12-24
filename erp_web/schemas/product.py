from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

from .image import DraftImageRef, ImageItem
from .mercadolibre import MercadoLibrePublication


PRODUCT_SCHEMA_VERSION = 5

# 这些本体标注有独立语义，不能作为包装三边或由外廓猜算。
BODY_DETAIL_FIELDS = ("diameter_cm", "thickness_cm", "depth_cm")
BODY_FIELDS = ("length_cm", "width_cm", "height_cm", *BODY_DETAIL_FIELDS, "weight_kg")

PackageEstimateOrigin = Literal["ai", "derived", "supplier"]
PackagingProfile = Literal["auto", "soft_bag", "carton", "fragile", "retail_box"]
PackageMode = Literal["derived", "independent", "manual"]


class ConfirmedEdgeEstimate(TypedDict):
    """已确认的包装量区间与依据，适用于 cm 边长和 kg 毛重。"""
    low: float
    suggested: float
    high: float
    basis: str
    origin: NotRequired[PackageEstimateOrigin]


class ProductDimensionSource(TypedDict):
    kind: Literal["image", "ocr", "group", "reference"]
    sha256: NotRequired[str]
    ocr_version: NotRequired[str]
    source_sku_id: str
    asset_id: str
    value: float
    basis: str


class ProductSkuBundleComponent(TypedDict):
    sku_id: str
    quantity: int


class ProductSku(TypedDict, total=False):
    """商品规格的默认图片仅引用商品图片池资产，采集地址保留在 source.skus。"""

    id: str
    master_sku: str
    source_sku_id: str
    source_offer_id: str
    source_spec_id: str
    name: str
    options: dict[str, str]
    cost_cny: str
    supplier_stock: str
    image_asset_id: str
    barcode: str
    product_dimensions: dict[str, str]
    product_dimension_basis: str
    product_dimension_sources: dict[str, ProductDimensionSource]
    packaging_profile: PackagingProfile
    package_mode: PackageMode
    rigid_capacity_ml: float
    package_dimensions: dict[str, str]
    package_estimates: dict[str, ConfirmedEdgeEstimate]
    battery: bool
    liquid: bool
    active: bool
    source_snapshot: dict[str, Any]
    bundle_components: list[ProductSkuBundleComponent]
    weight_override: bool


class SourceVideoAsset(TypedDict, total=False):
    url: str
    cover_url: str
    title: str
    position: str


class VideoAsset(TypedDict):
    id: str
    filename: str
    size_bytes: int
    duration: float
    width: int
    height: int
    fps: float
    codec: str
    source_url: NotRequired[str]
    kind: NotRequired[str]
    project_id: NotRequired[str]
    source_id: NotRequired[str]


class ProductSource(TypedDict, total=False):
    source_platform: str
    source_url: str
    title: str
    price: str
    legacy_product_cost_cny: str
    currency: str
    material: str
    package_contents: list[str]
    variants: list[dict[str, Any]]
    skus: list[dict[str, Any]]
    attributes: dict[str, Any]
    attribute_matches: dict[str, Any]
    dimensions: dict[str, str]
    package_dimensions: dict[str, str]
    product_weight_kg: str
    package_weight_kg: str
    weight_kg: str
    images: list[str]
    image_pool: list[ImageItem]
    source_videos: list[SourceVideoAsset]
    video_pool: list[VideoAsset]
    collect_status: str
    collect_logs: list[Any]
    collect_diagnostics: dict[str, Any]
    brand: str
    model: str
    sku: str
    created_at: str


class MercadoLibreSiteToSell(TypedDict, total=False):
    """一个 CBT marketplace operation 及其可独立配置的销售条件。"""

    site_id: str
    logistic_type: str
    price: float | str
    net_proceeds: float | str
    listing_type_id: str
    status: str
    free_shipping: bool
    sale_terms: list[dict[str, Any]]


class DraftCategoryBlock(TypedDict, total=False):
    """服务端记录的类目筛查阻断或待确认事实（不替代实时禁售名单比对）。"""

    code: str
    reason: str
    matched_category_ids: list[str]
    matched_forbidden_ids: list[str]
    checked_at: str


class CopyBasis(TypedDict, total=False):
    """草稿文案对已选 SKU 与商品事实的覆盖证明。"""

    version: int
    platform: str
    language: str
    sku_facts: dict[str, str]
    shared_copy_digest: str
    sku_title_digests: dict[str, str]
    review_mode: Literal["generated", "manual_confirmed"]


class DraftTargetSite(TypedDict, total=False):
    platform: str
    site: str
    language: str
    listing_currency: str
    currency_fingerprint: str
    category_id: str
    description_category_id: str
    category_path: str
    attributes: dict[str, Any]
    validation_errors: list[Any]
    category_precheck: dict[str, Any]
    category_block: DraftCategoryBlock
    publish_status: str
    status: str
    last_precheck: dict[str, Any]
    last_precheck_target: dict[str, Any]
    last_publish_task: dict[str, Any]
    sites_to_sell: list[MercadoLibreSiteToSell]


class PlatformDraft(TypedDict, total=False):
    images_manually_modified_at: str
    image_preparation: dict[str, str]
    sku_items: list[dict[str, Any]]
    grouping: dict[str, Any]
    draft_id: str
    product_id: str
    source_product_id: str
    platform: str
    platforms: list[str]
    enabled: bool
    site: str
    country: str
    status: str
    publish_status: str
    # Mercado traditional /global/items 的 CBT 根英文标题；本地化标题仍为 title。
    global_title: str
    title: str
    description: str
    category_id: str
    description_category_id: str
    category_path: str
    target_sites: list[DraftTargetSite]
    attributes: dict[str, Any]
    pricing: dict[str, Any]
    search_terms: list[str]
    copy_warnings: list[str]
    language: str
    validation_errors: list[Any]
    images: list[DraftImageRef]
    video_asset_ids: list[str]
    sale_terms: list[dict[str, Any]]
    guarantee_period: dict[str, Any]
    allow_gtin_exemption: bool
    shipping: dict[str, Any]
    category_precheck: dict[str, Any]
    category_block: DraftCategoryBlock
    last_precheck: dict[str, Any]
    last_precheck_target: dict[str, Any]
    last_publish_task: dict[str, Any]
    ai_copy_ready: bool
    copy_generated_at: str
    copy_source: str
    copy_operation_key: str
    copy_sku_ids: list[str]
    copy_basis: CopyBasis
    created_at: str
    updated_at: str


class Product(TypedDict, total=False):
    schema_version: int
    product_id: str
    name: str
    brand: str
    model: str
    category: str
    target_customer: str
    sku: str
    stock: str
    upc: str
    materials: list[str]
    package_includes: list[str]
    colors: list[str]
    avoid_claims: list[str]
    dimensions: str
    weight_kg: str
    source: ProductSource
    drafts: dict[str, PlatformDraft]
    marketplace_terms: dict[str, Any]
    attributes: dict[str, Any]
    listing_overrides: dict[str, Any]
    copy_results: dict[str, Any]
    sku_items: list[ProductSku]
    pricing_defaults: dict[str, Any]
    publish_preview: dict[str, Any]
    collect_status: str
    collect_logs: list[Any]
    workflow_statuses: dict[str, str]
    in_library: bool
    created_at: str
    updated_at: str


__all__ = [
    "PRODUCT_SCHEMA_VERSION",
    "PackageEstimateOrigin",
    "PackageMode",
    "PackagingProfile",
    "CopyBasis",
    "DraftCategoryBlock",
    "DraftTargetSite",
    "MercadoLibreSiteToSell",
    "PlatformDraft",
    "Product",
    "ProductSku",
    "ProductSkuBundleComponent",
    "ConfirmedEdgeEstimate",
    "ProductSource",
]
