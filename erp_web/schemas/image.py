from __future__ import annotations

from typing import Any, TypedDict

from erp_web.schemas.image_hosting import ImageDeliveryFields


class ImageItem(ImageDeliveryFields, total=False):
    id: str
    path: str
    thumb_url: str
    preview_url: str
    original_url: str
    fallback_thumb_url: str
    fallback_preview_url: str
    width: int
    height: int
    size_label: str
    origin: str
    usage: str
    platforms: list[str]
    selected: bool
    is_main: bool
    is_sku: bool
    order: int
    status: str
    sku: str
    note: str
    derived_from_id: str
    source_asset_id: str
    target_language: str
    provider: str
    translate_job_id: str
    delivery_error: str
    platform_picture_id: str
    mercadolibre_picture_id: str
    upload_status: str
    upload_error: str
    uploaded_at: str
    platform_uploads: dict[str, dict[str, Any]]
    raw: dict[str, Any]


class DraftImageRef(TypedDict, total=False):
    asset_id: str
    role: str
    order: int
    label: str
    note: str
    alt_text: str
    source_asset_id: str
