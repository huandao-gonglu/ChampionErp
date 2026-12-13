"""商品共享视频素材。SKU 未指定时继承，显式空列表表示不使用视频。"""
import re

MAX_VIDEOS = 6
MAX_VIDEO_BYTES = 100_000_000
VIDEO_ID = re.compile(r"[a-f0-9]{64}")
PENDING_VIDEO = "pending-video:"


def video_ids(draft: dict, row: dict) -> list[str]:
    return row.get("overrides", {}).get("video_asset_ids", draft.get("video_asset_ids", []))


def references_video(draft: dict, asset_id: str) -> bool:
    return asset_id in draft.get("video_asset_ids", []) or any(
        asset_id in video_ids(draft, row) for row in draft.get("sku_items", [])
    )


def validate_video_bindings(product: dict, draft: dict) -> None:
    pool = {item["id"] for item in product.get("source", {}).get("video_pool", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)}
    for owner in [draft, *(row.get("overrides", {}) for row in draft.get("sku_items", []))]:
        ids = owner.get("video_asset_ids", [])
        if not isinstance(ids, list) or len(ids) > MAX_VIDEOS:
            raise ValueError("每组最多可选 6 个视频")
        if any(not isinstance(key, str) or not VIDEO_ID.fullmatch(key) or key not in pool for key in ids):
            raise ValueError("视频不属于当前商品，请刷新后重新选择")
        if len(set(ids)) != len(ids):
            raise ValueError("同一组中不能重复选择视频")
        if ids and draft.get("platform") != "yandex":
            raise ValueError("当前仅 Yandex 支持随草稿发布视频")
