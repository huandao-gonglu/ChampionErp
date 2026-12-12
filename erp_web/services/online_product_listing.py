"""在线列表的纯查询投影：按平台组合关系分组、筛选和分页，不改变刊登身份。"""
from __future__ import annotations

from typing import Any, Literal

from erp_web.schemas.online_product_capabilities import (
    OnlineGroupSummary, OnlineListingSummary, OnlineProductFields, validate_online_fields,
)
from erp_web.schemas.online_products import OnlineFeedbackSummary, OnlineListing, OnlineProductGroup, digest
from erp_web.product_model.online_listing_summary import summarize_yandex_status
from erp_web.product_model.online_published_at import listing_sort_key, resolve_listing_published_at


def _with_resolved_published_at(listing: OnlineListing) -> OnlineListing:
    ts, source = resolve_listing_published_at(listing)
    if listing.published_at == ts and listing.published_at_source == source:
        return listing
    return listing.model_copy(update={"published_at": ts, "published_at_source": source})


def warehouse_projection(listing, warehouse_id=''):
    if not warehouse_id:
        return summarize_yandex_status(listing.model_copy())
    catalog = listing.snapshot.get('warehouse_catalog', [])
    warehouse = next((row for row in catalog if str(row['id']) == warehouse_id), None)
    stock = next((row for row in listing.stocks if row.id == warehouse_id), None)
    if not warehouse and stock is None:
        return None
    campaign_id = warehouse['campaign_id'] if warehouse else stock.campaign_id
    market = next((row for row in listing.markets if row.id == campaign_id), None)
    result = listing.model_copy()
    result.raw_status = market.raw_status if market else ''
    hidden = listing.snapshot.get('hidden_campaigns', {}).get(campaign_id, False)
    result.sale_state = 'paused' if hidden else 'active' if result.raw_status == 'PUBLISHED' and not result.archived else 'unknown'
    result.stocks = [stock] if stock else []
    result.markets = [market] if market else []
    result.prices = [price for price in listing.prices if price.id in ('business', 'campaign:' + campaign_id)
                     or price.id == 'campaign' and campaign_id == listing.account_id.split(':', 1)[1]]
    return summarize_yandex_status(result)


def _group_identity(listing: OnlineListing) -> str:
    """只使用平台返回的组合身份；标题、SKU 前缀和本地草稿不作为合并依据。"""
    if listing.platform == "yandex":
        value = listing.snapshot.get("offer", {}).get("groupId")
    elif listing.platform == "mercadolibre" and listing.model == "user_products":
        value = listing.snapshot.get("user_product", {}).get("family_id")
    else:
        value = None
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
        return ""
    return "group-" + digest([listing.platform, listing.account_id, str(value)])[:32]


_STOCK_STATES = frozenset({"", "in_stock", "out_of_stock", "unknown"})
_ISSUE_STATES = frozenset({"", "attention", "error", "warning", "clean"})
_PRICE_STATES = frozenset({"", "priced", "missing", "read_error"})
_GROUP_KINDS = frozenset({"", "group", "single"})


def _matches_stock_state(listing: OnlineListing, stock_state: str) -> bool:
    if not stock_state:
        return True
    known = [scope.quantity for scope in listing.stocks if scope.quantity is not None]
    if stock_state == "unknown":
        return not known
    if stock_state == "in_stock":
        return bool(known) and sum(known) > 0
    return bool(known) and sum(known) == 0


def _matches_issue_state(listing: OnlineListing, issue_state: str) -> bool:
    if not issue_state:
        return True
    if issue_state == "attention":
        return listing.sale_state not in ("active", "paused") or bool(listing.errors) or bool(listing.platform_issues)
    if issue_state == "error":
        return bool(listing.errors) or any(item.severity == "error" for item in listing.platform_issues)
    if issue_state == "warning":
        return any(item.severity == "warning" for item in listing.platform_issues)
    return not listing.errors and not listing.platform_issues


def _matches_price_state(listing: OnlineListing, price_state: str) -> bool:
    if not price_state:
        return True
    has_price = any(bool((scope.amount or "").strip()) for scope in listing.prices)
    if price_state == "priced":
        return has_price
    if price_state == "missing":
        return not has_price
    return any(bool(scope.read_error) for scope in listing.prices)


def _matching_groups(records: list[OnlineListing], *, query: str, status: str, market: str,
                     group_id: str = "", stock_state: str = "", issue_state: str = "",
                     price_state: str = "", group_kind: str = "") -> list[tuple[OnlineProductGroup, list[OnlineListing]]]:
    """页面与工具共用组合身份、顺序和筛选，避免两种入口解释不同的第一项。"""
    if stock_state not in _STOCK_STATES:
        raise ValueError("库存状态筛选参数无效")
    if issue_state not in _ISSUE_STATES:
        raise ValueError("平台反馈筛选参数无效")
    if price_state not in _PRICE_STATES:
        raise ValueError("价格状态筛选参数无效")
    if group_kind not in _GROUP_KINDS:
        raise ValueError("商品形态筛选参数无效")
    groups: dict[str, list[OnlineListing]] = {}
    for listing in records:
        resolved = _with_resolved_published_at(listing)
        key = _group_identity(resolved) or "single-" + resolved.id
        groups.setdefault(key, []).append(resolved)

    ordered_groups = [
        (key, sorted(members, key=listing_sort_key))
        for key, members in groups.items()
    ]
    ordered_groups.sort(key=lambda pair: listing_sort_key(pair[1][0]))

    needle = query.strip().casefold()
    matched_groups: list[tuple[OnlineProductGroup, list[OnlineListing]]] = []
    for key, members in ordered_groups:
        if group_id and key != group_id:
            continue
        kind: Literal["group", "single"] = "group" if len(members) > 1 else "single"
        if group_kind and kind != group_kind:
            continue
        matched = [row for row in members
                   if (not needle or needle in f"{row.title} {row.seller_sku} {row.remote_id}".casefold())
                   and (not status or row.raw_status == status)
                   and (not market or any(m.site_id == market for m in row.markets))
                   and _matches_stock_state(row, stock_state)
                   and _matches_issue_state(row, issue_state)
                   and _matches_price_state(row, price_state)]
        if not matched:
            continue
        first = members[0]
        group = OnlineProductGroup(id=key, title=first.title or first.remote_id,
                                   kind=kind,
                                   item_ids=[row.id for row in matched], total_count=len(members),
                                   feedback_summary=OnlineFeedbackSummary(
                                       affected_sku_count=sum(bool(row.platform_issues) for row in members),
                                       error_count=sum(issue.severity == "error" for row in members for issue in row.platform_issues),
                                       warning_count=sum(issue.severity == "warning" for row in members for issue in row.platform_issues)))
        matched_groups.append((group, matched))
    return matched_groups


def listing_page(records: list[OnlineListing], *, query: str, status: str, market: str,
                 page: int, per_page: int = 25, stock_state: str = "", issue_state: str = "",
                 price_state: str = "", group_kind: str = "", selection_ids: tuple[str, ...] = (),
                 clamp_page: bool = False) -> dict[str, Any]:
    matched_groups = _matching_groups(records, query=query, status=status, market=market,
                                      stock_state=stock_state, issue_state=issue_state,
                                      price_state=price_state, group_kind=group_kind)
    selection = {}
    if selection_ids:
        available = {row.id for row in records}
        wanted = set(selection_ids)
        by_id = {row.id: row for _, members in matched_groups for row in members if row.id in wanted}
        matched = [key for key in selection_ids if key in by_id]
        selection = dict(matched_ids=matched,
                         hidden_ids=[key for key in selection_ids if key in available and key not in by_id],
                         unavailable_ids=[key for key in selection_ids if key not in available],
                         selected_items=[by_id[key].model_dump(exclude={"snapshot"}) for key in matched])
    page = max(1, min(page, (len(matched_groups) + per_page - 1) // per_page) if clamp_page else page)
    selected = matched_groups[(page - 1) * per_page:page * per_page]
    return {
        **selection,
        "items": [row.model_dump(exclude={"snapshot"}) for _, members in selected for row in members],
        "groups": [group.model_dump() for group, _ in selected],
        "total": len(matched_groups),
        "listing_total": sum(len(members) for _, members in matched_groups),
        "page": page,
        "per_page": per_page,
    }


def project_listing_fields(listing: OnlineListing, fields: list[str], *, group_id: str = "") -> dict[str, Any]:
    """投影公开业务字段；数组完整返回，缺失值与真实 null 分开报告。"""
    listing = _with_resolved_published_at(listing)
    fields = validate_online_fields(fields)
    data = listing.model_dump(include={path.split(".")[0] for path in fields})
    values: dict[str, Any] = {}
    missing = []
    for path in fields:
        current: Any = data
        prefix = []
        for part in path.split("."):
            if isinstance(current, list):
                raise ValueError(f"字段 {path} 穿过数组，请整体读取 {'.'.join(prefix)}，保留业务范围和单位")
            if not isinstance(current, dict) or part not in current:
                missing.append(path)
                break
            current = current[part]
            prefix.append(part)
        else:
            values[path] = current
    metadata = set(OnlineProductFields.model_fields) - {"group_id", "values", "missing_fields"}
    return {
        **listing.model_dump(include=metadata),
        "group_id": group_id or _group_identity(listing) or "single-" + listing.id,
        "values": values, "missing_fields": missing,
    }


def listing_summary_page(records: list[OnlineListing], *, query: str, status: str, market: str,
                         page: int, limit: int, view: Literal["groups", "listings"],
                         group_id: str = "", fields: list[str] | None = None) -> dict[str, Any]:
    """先按节点或刊登分页，再投影摘要或字段；不序列化整组详情或完整成员 ID 列表。"""
    requested_fields = validate_online_fields(fields or [])
    matched = _matching_groups(records, query=query, status=status, market=market, group_id=group_id)
    listing_total = sum(len(members) for _, members in matched)
    offset = (page - 1) * limit
    selected: list[tuple[OnlineProductGroup, list[OnlineListing], list[OnlineListing]]] = []
    if view == "groups":
        total = len(matched)
        selected = [(group, members, members[:1]) for group, members in matched[offset:offset + limit]]
    else:
        total = listing_total
        position = 0
        for group, members in matched:
            start, end = max(0, offset - position), min(len(members), offset + limit - position)
            if start < end:
                selected.append((group, members, members[start:end]))
            position += len(members)

    summary_fields = set(OnlineListingSummary.model_fields) - {"group_id"}
    return {
        "view": view,
        "items": ([] if requested_fields else
                  [{**row.model_dump(include=summary_fields), "group_id": group.id}
                   for group, _, rows in selected for row in rows]),
        "records": ([project_listing_fields(row, requested_fields, group_id=group.id)
                     for group, _, rows in selected for row in rows] if requested_fields else []),
        "groups": [OnlineGroupSummary(
            id=group.id, title=group.title, kind=group.kind, total_count=group.total_count,
            matched_count=len(members), representative_id=members[0].id,
            feedback_summary=group.feedback_summary,
        ).model_dump() for group, members, _ in selected],
        "total": total, "listing_total": listing_total, "page": page, "per_page": limit,
        "next_page": page + 1 if offset + limit < total else None,
    }
