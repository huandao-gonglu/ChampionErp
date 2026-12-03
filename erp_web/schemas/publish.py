from __future__ import annotations

from typing import Any, TypedDict

from .product import Product

PENDING_ASSET_PREFIX = "pending-asset:"


def format_pending_asset_ref(asset_id: str, source_sha256: str) -> str:
    normalized_id = str(asset_id or "").strip()
    normalized_sha = str(source_sha256 or "").strip().lower()
    if not normalized_id or len(normalized_sha) != 64 or any(c not in "0123456789abcdef" for c in normalized_sha):
        raise ValueError("待发布图片引用缺少有效 asset_id 或 SHA-256 摘要")
    return f"{PENDING_ASSET_PREFIX}{normalized_id}:{normalized_sha}"


def parse_pending_asset_ref(value: Any) -> tuple[str, str] | None:
    text = str(value or "").strip()
    if not text.startswith(PENDING_ASSET_PREFIX):
        return None
    body = text[len(PENDING_ASSET_PREFIX):]
    asset_id, sep, digest = body.rpartition(":")
    if not sep or not asset_id or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    return asset_id, digest


def is_pending_asset_ref(value: Any) -> bool:
    return parse_pending_asset_ref(value) is not None


class PublishConfirmation(TypedDict, total=False):
    """原发布任务的最近查询证据；后续查询计划由 TaskConfirmationStore 持有。"""

    submitted_at: str
    next_check_at: str
    last_checked_at: str
    check_error: str
    requires_attention: bool


class PublishPlatformState(TypedDict, total=False):
    platform: str
    product_id: str
    draft_id: str
    site: str
    status: str
    stage: str
    error: str
    result: dict[str, Any] | None
    attempts: int
    created_at: str
    updated_at: str
    category_id: str
    confirmation: PublishConfirmation


class PublishJob(TypedDict, total=False):
    job_id: str
    draft_id: str
    status: str
    product_name: str
    product: Product
    platforms: dict[str, PublishPlatformState]
    persisted_drafts: dict[str, dict[str, Any]]
    created_at: str
    updated_at: str


class PublishJobSiteToSellSummary(TypedDict):
    """发布队列公开摘要中的销售子市场白名单。"""

    site_id: str
    logistic_type: str


class PublishJobMarketResultSummary(TypedDict):
    """统一刊登内单个销售市场的公开结果。"""

    site_id: str
    logistic_type: str
    status: str
    item_id: str
    error: str
    error_code: str


class PublishJobPlatformSummary(TypedDict):
    """单个平台的轻量发布状态，不包含已批准 payload。"""

    platform: str
    draft_id: str
    site: str
    sites_to_sell: list[PublishJobSiteToSellSummary]
    market_results: list[PublishJobMarketResultSummary]
    status: str
    stage: str
    attempts: int
    error: str
    error_code: str
    next_action: str
    updated_at: str
    confirmation: PublishConfirmation


class PublishJobSummary(TypedDict):
    """``GET /api/publish-bus/jobs`` 的单条任务摘要。"""

    job_id: str
    product_id: str
    product_name: str
    draft_id: str
    status: str
    raw_status: str
    stage: str
    attempts: int
    error: str
    error_code: str
    next_action: str
    platforms: list[PublishJobPlatformSummary]
    created_at: str
    updated_at: str


__all__ = [
    "PENDING_ASSET_PREFIX",
    "format_pending_asset_ref",
    "is_pending_asset_ref",
    "parse_pending_asset_ref",
    "PublishConfirmation",
    "PublishJob",
    "PublishJobMarketResultSummary",
    "PublishJobPlatformSummary",
    "PublishJobSiteToSellSummary",
    "PublishJobSummary",
    "PublishPlatformState",
]
