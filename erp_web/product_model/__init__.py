# -*- coding: utf-8 -*-
"""Public product model API."""

from __future__ import annotations

from .category_model import apply_category_target_updates, apply_category_selection, unresolved_required_category_attributes, validate_category_precheck
from .common import (
    IMAGE_ORIGINS,
    IMAGE_USAGES,
    PLATFORMS,
    SOURCE_IMAGE_ORIGINS,
    normalize_list,
    parse_dimension_measurement,
    parse_dimensions_text,
    text_or_empty,
)
from .attribute_matching import source_package_dimensions, source_product_dimensions
from .package_facts import (
    derive_package_estimates,
    estimated_package_fields,
    package_endpoint_product,
    package_field_state,
    pricing_package_dimensions,
    resolve_packaging_profile,
    sku_missing_unresolvable_package,
    sku_package_states,
)
from .defaults import (
    default_collect_diagnostics,
    default_draft,
    default_pricing,
    default_product_model,
    default_source,
)
from .draft_image_model import (
    apply_created_image_refs_to_draft,
    default_draft_image_ref,
    draft_image_asset_ids,
    draft_image_refs_from_assets,
    draft_image_refs_from_pool,
    normalize_draft_image_ref,
    normalize_draft_image_refs,
    normalize_draft_image_role,
)
from .image_pool_model import (
    default_image_pool_item,
    image_pool_refs,
    normalize_image_pool,
    normalize_image_pool_item,
    normalize_platforms,
)
from .merge_model import (
    apply_copy_payload_to_draft,
    merge_source_partial_result,
    mercadolibre_sales_condition_basis,
    mercadolibre_sales_operation_keys,
    normalize_category_block,
    normalize_draft_target_site,
    normalize_mercadolibre_sites_to_sell,
    normalize_platform_draft,
    normalize_product_model,
    validate_platform_draft_root_fields,
    validate_product_root_fields,
)
from .mercadolibre_publication import (
    canonicalize_mercadolibre_siteless_user_product_id,
    mercadolibre_publication_from_response,
    mercadolibre_publication_has_failures,
    normalize_mercadolibre_market_publication,
    normalize_mercadolibre_publication,
)
from .draft_progress import (
    build_forbidden_categories_map,
    compute_draft_progress,
    draft_progress_facts_from_raw,
)
from .platform_sku import (
    draft_has_remote_listing,
)
from .sku_model import compact_persisted_exchange_rates

__all__ = [
    "IMAGE_ORIGINS",
    "IMAGE_USAGES",
    "PLATFORMS",
    "SOURCE_IMAGE_ORIGINS",
    "apply_category_target_updates",
    "apply_category_selection",
    "apply_copy_payload_to_draft",
    "build_forbidden_categories_map",
    "canonicalize_mercadolibre_siteless_user_product_id",
    "compact_persisted_exchange_rates",
    "compute_draft_progress",
    "default_collect_diagnostics",
    "default_draft",
    "default_draft_image_ref",
    "default_image_pool_item",
    "default_pricing",
    "default_product_model",
    "default_source",
    "apply_created_image_refs_to_draft",
    "draft_image_asset_ids",
    "draft_image_refs_from_assets",
    "draft_image_refs_from_pool",
    "draft_has_remote_listing",
    "draft_progress_facts_from_raw",
    "image_pool_refs",
    "merge_source_partial_result",
    "mercadolibre_sales_condition_basis",
    "mercadolibre_sales_operation_keys",
    "mercadolibre_publication_from_response",
    "mercadolibre_publication_has_failures",
    "normalize_category_block",
    "normalize_draft_image_ref",
    "normalize_draft_image_refs",
    "normalize_draft_image_role",
    "normalize_draft_target_site",
    "normalize_mercadolibre_sites_to_sell",
    "normalize_mercadolibre_market_publication",
    "normalize_mercadolibre_publication",
    "normalize_image_pool",
    "normalize_image_pool_item",
    "normalize_list",
    "normalize_platform_draft",
    "normalize_platforms",
    "normalize_product_model",
    "derive_package_estimates",
    "estimated_package_fields",
    "package_endpoint_product",
    "package_field_state",
    "parse_dimension_measurement",
    "parse_dimensions_text",
    "pricing_package_dimensions",
    "resolve_packaging_profile",
    "sku_missing_unresolvable_package",
    "sku_package_states",
    "source_package_dimensions",
    "source_product_dimensions",
    "text_or_empty",
    "unresolved_required_category_attributes",
    "validate_category_precheck",
    "validate_platform_draft_root_fields",
    "validate_product_root_fields",
]
