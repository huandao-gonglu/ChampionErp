"""在线商品发布时间的纯解析、合并与排序键逻辑；不访问网络或数据库。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

PublishedAtSource = Literal["", "platform", "local_publish", "price_updated"]

_SOURCE_RANK: dict[PublishedAtSource, int] = {
    "": 0,
    "price_updated": 1,
    "local_publish": 3,
    "platform": 4,
}
_EXPLICIT_UNSPECIFIED_RANK = 2


def parse_utc_datetime(value: Any, *, assume_local: bool = False) -> datetime | None:
    """将 ISO-8601 时间文本解析为 UTC datetime；无效值返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text[-1] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        tz = datetime.now().astimezone().tzinfo if assume_local else timezone.utc
        parsed = parsed.replace(tzinfo=tz or timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_utc_datetime(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_published_at(value: Any, *, assume_local: bool = False) -> str:
    parsed = parse_utc_datetime(value, assume_local=assume_local)
    return format_utc_datetime(parsed) if parsed is not None else ""


def _earliest_utc(values: list[Any], *, assume_local: bool = False) -> str:
    parsed = [dt for item in values if (dt := parse_utc_datetime(item, assume_local=assume_local)) is not None]
    if not parsed:
        return ""
    return format_utc_datetime(min(parsed))


def _first_utc(values: list[Any], *, assume_local: bool = False) -> str:
    for item in values:
        normalized = normalize_published_at(item, assume_local=assume_local)
        if normalized:
            return normalized
    return ""


def _effective_rank(ts: str, source: PublishedAtSource) -> int:
    if not ts:
        return 0
    if source == "":
        return _EXPLICIT_UNSPECIFIED_RANK
    return _SOURCE_RANK.get(source, 0)


def snapshot_published_at(platform: str, snapshot: dict[str, Any] | None) -> tuple[str, PublishedAtSource]:
    """从平台原始快照提取发布时间及其可信来源；Yandex 无官方创建时间时仅提取基础价更新时间作参考。"""
    if not isinstance(snapshot, dict):
        return "", ""
    if platform == "mercadolibre":
        parent = snapshot.get("parent") if isinstance(snapshot.get("parent"), dict) else {}
        user_product = snapshot.get("user_product") if isinstance(snapshot.get("user_product"), dict) else {}
        direct = _first_utc([
            parent.get("date_created"),
            parent.get("start_time"),
            user_product.get("date_created"),
        ])
        if direct:
            return direct, "platform"
        children = snapshot.get("children") if isinstance(snapshot.get("children"), dict) else {}
        child_time = _earliest_utc([
            child.get("date_created")
            for child in children.values()
            if isinstance(child, dict)
        ])
        if child_time:
            return child_time, "platform"
        return "", ""
    if platform == "ozon":
        info = snapshot.get("info") if isinstance(snapshot.get("info"), dict) else {}
        created = normalize_published_at(info.get("created_at"))
        return (created, "platform") if created else ("", "")
    if platform == "yandex":
        offer = snapshot.get("offer") if isinstance(snapshot.get("offer"), dict) else {}
        default_price = snapshot.get("default_price") if isinstance(snapshot.get("default_price"), dict) else {}
        campaign = snapshot.get("campaign") if isinstance(snapshot.get("campaign"), dict) else {}
        campaigns = snapshot.get("campaigns") if isinstance(snapshot.get("campaigns"), dict) else {}
        candidates: list[Any] = [
            (offer.get("basicPrice") or {}).get("updatedAt") if isinstance(offer.get("basicPrice"), dict) else None,
            default_price.get("updatedAt"),
            (campaign.get("basicPrice") or {}).get("updatedAt") if isinstance(campaign.get("basicPrice"), dict) else None,
        ]
        for row in campaigns.values():
            if isinstance(row, dict) and isinstance(row.get("basicPrice"), dict):
                candidates.append(row["basicPrice"].get("updatedAt"))
        price_time = _earliest_utc(candidates)
        return (price_time, "price_updated") if price_time else ("", "")
    return "", ""


def merge_published_at(
    first: tuple[str, PublishedAtSource],
    second: tuple[str, PublishedAtSource],
) -> tuple[str, PublishedAtSource]:
    """按来源优先级（platform > local_publish > 显式值 > price_updated）合并，同级保留更早的 UTC 时刻。"""
    ts_a = normalize_published_at(first[0])
    src_a: PublishedAtSource = first[1] if ts_a else ""
    ts_b = normalize_published_at(second[0])
    src_b: PublishedAtSource = second[1] if ts_b else ""
    rank_a = _effective_rank(ts_a, src_a)
    rank_b = _effective_rank(ts_b, src_b)
    if rank_a != rank_b:
        return (ts_a, src_a) if rank_a > rank_b else (ts_b, src_b)
    if rank_a == 0:
        return "", ""
    dt_a = parse_utc_datetime(ts_a)
    dt_b = parse_utc_datetime(ts_b)
    if dt_a is not None and dt_b is not None:
        return (ts_a, src_a) if dt_a <= dt_b else (ts_b, src_b)
    return (ts_a, src_a) if ts_a else (ts_b, src_b)


def resolve_listing_published_at(listing: Any) -> tuple[str, PublishedAtSource]:
    """纯计算刊登的有效发布时间及来源，不修改入参对象。"""
    explicit = (str(getattr(listing, "published_at", "") or ""), getattr(listing, "published_at_source", "") or "")
    derived = snapshot_published_at(str(getattr(listing, "platform", "") or ""), getattr(listing, "snapshot", None))
    return merge_published_at(explicit, derived)


def hydrate_listing_published_at(listing: Any) -> Any:
    """在原地补齐规范化后的 published_at 与 published_at_source。"""
    ts, source = resolve_listing_published_at(listing)
    listing.published_at = ts
    listing.published_at_source = source
    return listing


def listing_sort_key(listing: Any) -> tuple[int, float, int, float]:
    """发布时间倒序（最新在前）；缺失时按最近同步时间倒序，同值由 Timsort 保持原相对顺序。"""
    published_ts, _ = resolve_listing_published_at(listing)
    pub_dt = parse_utc_datetime(published_ts)
    sync_candidates = [
        dt
        for field in ("basic_synced_at", "synced_at")
        if (dt := parse_utc_datetime(getattr(listing, field, ""))) is not None
    ]
    sync_dt = max(sync_candidates) if sync_candidates else None
    return (
        0 if pub_dt is not None else 1,
        -pub_dt.timestamp() if pub_dt is not None else 0.0,
        0 if sync_dt is not None else 1,
        -sync_dt.timestamp() if sync_dt is not None else 0.0,
    )


__all__ = [
    "PublishedAtSource",
    "format_utc_datetime",
    "hydrate_listing_published_at",
    "listing_sort_key",
    "merge_published_at",
    "normalize_published_at",
    "parse_utc_datetime",
    "resolve_listing_published_at",
    "snapshot_published_at",
]
