"""Yandex 订单读取，使用当前 business orders 接口；分页不截断为成功。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from erp_web.marketplaces.yandex_http import request_yandex_json
from erp_web.services.order_handover_service import enrich_yandex_handover
from erp_web.runtime_units.order_notifications import identifier
from erp_web.schemas.orders import (
    OrderAmountBreakdown,
    OrderDataError,
    OrderLine,
    OrderNotReadyError,
    OrderSnapshot,
)

_MSK = timezone(timedelta(hours=3))
_MAX_ORDER_IDS = 50
_MAX_CAMPAIGN_IDS = 50
_MAX_DATE_WINDOW_DAYS = 30
_KNOWN_BUCKET_SPAN_DAYS = 27
_DEFAULT_WINDOW_SAFE_DAYS = 28
_LEGACY_LOOKBACK_WINDOWS = 6


def _parse_msk_date(value: str) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.astimezone(_MSK).date() if parsed.tzinfo else parsed.date()
    except (TypeError, ValueError):
        return None


def _creation_window(start_day: date, end_day: date, today: date) -> dict[str, str]:
    # creationDateFrom 含头、creationDateTo 不含尾；前后留 1 天缓冲覆盖时区跨日。
    date_from = start_day - timedelta(days=1)
    date_to = end_day + timedelta(days=2)
    cap = today + timedelta(days=1)
    if date_to > cap and date_from < cap:
        date_to = cap
    if date_to <= date_from:
        date_to = date_from + timedelta(days=1)
    return {
        "creationDateFrom": date_from.isoformat(),
        "creationDateTo": date_to.isoformat(),
    }


def _legacy_anchor_date(snapshot: OrderSnapshot, today: date) -> date:
    candidates = [
        parsed
        for value in (
            snapshot.updated_at,
            snapshot.shipment_deadline,
            getattr(snapshot, "checked_at", ""),
            snapshot.handover.checked_at if snapshot.handover else "",
        )
        if (parsed := _parse_msk_date(value)) is not None
    ]
    anchor = min(candidates) if candidates else today
    return min(anchor, today)


def _group_known_orders(
    entries: list[tuple[date, OrderSnapshot]],
) -> list[tuple[date, date, list[OrderSnapshot]]]:
    ordered = sorted(entries, key=lambda item: (item[0], item[1].account_id, item[1].order_id))
    buckets: list[tuple[date, date, list[OrderSnapshot]]] = []
    for day, snap in ordered:
        if (
            buckets
            and (day - buckets[-1][0]).days <= _KNOWN_BUCKET_SPAN_DAYS
            and len(buckets[-1][2]) < _MAX_ORDER_IDS
        ):
            start_day, _, items = buckets[-1]
            items.append(snap)
            buckets[-1] = (start_day, day, items)
        else:
            buckets.append((day, day, [snap]))
    return buckets


def normalize_yandex_amount(prices):
    """平台已按数量汇总金额；使用十进制定点加总，不能再次乘商品数量。"""
    if not prices or prices.get("payment") is None:
        return {"amount": "", "currency": "", "amount_breakdown": None}
    payment = prices["payment"]
    currency = payment.get("currencyId") if isinstance(payment, dict) else None
    if not isinstance(currency, str) or not currency:
        raise OrderDataError("Yandex 商品金额缺少币种")
    amounts = {}
    for key in ("payment", "subsidy", "cashback"):
        part = prices.get(key)
        if part is None:
            amounts[key] = Decimal(0)
            continue
        if not isinstance(part, dict) or part.get("currencyId") != currency:
            raise OrderDataError("Yandex 商品金额组成的币种不一致")
        try:
            value = Decimal(str(part.get("value")))
        except InvalidOperation as exc:
            raise OrderDataError("Yandex 商品金额不是有效数字") from exc
        if not value.is_finite() or value < 0:
            raise OrderDataError("Yandex 商品金额必须为非负有限数字")
        amounts[key] = value

    def money(value):
        # 至少保留两位小数，不提前舍入平台返回的精度。
        return format(value, f".{max(2, -value.as_tuple().exponent)}f")

    return {
        "amount": money(sum(amounts.values(), Decimal(0))),
        "currency": currency,
        "amount_breakdown": OrderAmountBreakdown(
            **{key: money(value) for key, value in amounts.items()}
        ),
    }


def normalize_yandex_shipment(delivery):
    """保留平台提供的日期精度；未返回时间或时区时不补造零点或偏移。"""
    shipment = (delivery or {}).get("shipment") or {}
    value = shipment.get("shipmentDate")
    if not value:
        return ""
    try:
        day = date.fromisoformat(value).isoformat()
        clock = shipment.get("shipmentTime")
        return f"{day}T{time.fromisoformat(clock).isoformat()}" if clock else day
    except (TypeError, ValueError) as exc:
        raise OrderDataError("Yandex 发货日期或时间格式无效") from exc


class YandexOrderAdapter:
    def __init__(self, config, *, shops=None, on_shops=None, today_provider=None):
        self.store = config["yandex"]
        self.account = identifier(self.store["campaign_id"])
        self.business = identifier(self.store["business_id"])
        self.shops = dict(shops) if shops is not None else {self.account: str(self.store.get("shop_name") or self.account)}
        self.on_shops = on_shops
        self._today_provider = today_provider or (lambda: datetime.now(_MSK).date())

    def _today(self) -> date:
        return self._today_provider()

    def pages(self, body, *, campaigns):
        cursor = ""
        seen = set()
        while True:
            data = request_yandex_json(
                "POST",
                f"/v1/businesses/{self.business}/orders",
                self.store["api_token"],
                {"campaignIds": [int(account) for account in campaigns], **body},
                query={"limit": 50, "pageToken": cursor},
            )
            rows = data.get("orders")
            if not isinstance(rows, list):
                raise OrderDataError("Yandex 订单响应缺少 orders")
            snapshots = [self.normalize(row) for row in rows]
            if any(row.account_id not in campaigns for row in snapshots):
                raise OrderDataError("Yandex 订单不属于本次查询店铺")
            # 同页跨店铺时，交货批次仍按真实 campaign 合批，不能借用默认发布店铺。
            enriched = {}
            for account in dict.fromkeys(row.account_id for row in snapshots):
                enriched.update((row.identity, row) for row in enrich_yandex_handover(
                    [row for row in snapshots if row.account_id == account],
                    account=account, api_token=self.store["api_token"], request=request_yandex_json,
                ))
            yield from (enriched[row.identity] for row in snapshots)
            cursor = str((data.get("paging") or {}).get("nextPageToken") or "")
            if not cursor:
                return
            if cursor in seen or not rows:
                raise OrderDataError("Yandex 订单分页未前进")
            seen.add(cursor)

    def normalize(self, row):
        delivery = row.get("delivery") or {}
        country = str(delivery.get("countryCode") or "").upper()
        account = str(row.get("campaignId") or "")
        if account not in self.shops:
            raise OrderDataError("Yandex 订单不属于当前店铺")
        status = str(row.get("status") or "")
        model = str(row.get("programType") or "")
        substatus = str(row.get("substatus") or "")
        state = {
            "DELIVERY": "shipped",
            "PICKUP": "shipped",
            "DELIVERED": "delivered",
            "CANCELLED": "cancelled",
            "RETURNED": "cancelled",
            "PARTIALLY_RETURNED": "delivered",
            "PENDING": "processing",
            "UNPAID": "processing",
            "PLACING": "processing",
        }.get(status, "unknown")
        if status == "PROCESSING":
            state = (
                "pending_shipment"
                if model in {"FBS", "DBS", "EXPRESS"}
                and substatus in {"STARTED", "READY_TO_SHIP", "PACKAGING"}
                else "processing"
            )
        items = [
            OrderLine(
                line_id=str(item.get("id") or ""),
                remote_id=str(item.get("offerId") or ""),
                sku=str(item.get("offerId") or ""),
                title=str(item.get("offerName") or ""),
                quantity=int(item.get("count") or 0),
                **normalize_yandex_amount(item.get("prices")),
            )
            for item in row.get("items") or []
        ]
        return OrderSnapshot(
            platform="yandex",
            account_id=account,
            order_id=identifier(row.get("orderId")),
            fulfillment=model,
            title=items[0].title if items else "",
            status=status,
            shipping_status=substatus,
            state=state,
            **normalize_yandex_amount(row.get("prices")),
            created_at=str(row.get("creationDate") or ""),
            updated_at=str(row.get("updateDate") or ""),
            shipment_deadline=normalize_yandex_shipment(row.get("delivery")),
            items=items,
            delivery={
                "warehouse_id": str(delivery.get("warehouseId") or ""),
                "method_id": str(delivery.get("deliveryServiceId") or ""),
                "method_name": str(delivery.get("serviceName") or ""),
                "carrier": str(delivery.get("deliveryPartnerType") or ""),
                "country": country if len(country) == 2 and country.isalpha() else "",
            },
        )

    def _fetch_batch(
        self,
        batch: list[OrderSnapshot],
        *,
        dates: dict[str, str] | None = None,
        checkpoint=None,
    ) -> list[OrderSnapshot]:
        if checkpoint:
            checkpoint()
        campaigns = list(dict.fromkeys(snap.account_id for snap in batch))
        order_ids = list(dict.fromkeys(int(snap.order_id) for snap in batch))
        body: dict[str, object] = {"orderIds": order_ids}
        if dates:
            body["dates"] = dates
        expected = {(snap.account_id, snap.order_id) for snap in batch}
        returned: set[tuple[str, str]] = set()
        found: list[OrderSnapshot] = []
        for row in self.pages(body, campaigns=campaigns):
            key = (row.account_id, row.order_id)
            if key not in expected:
                raise OrderDataError("Yandex 返回了未请求的订单")
            if key in returned:
                raise OrderDataError("Yandex 订单分页重复")
            returned.add(key)
            found.append(row)
        return found

    def _fetch_single(
        self,
        account_id: str,
        order_id: str,
        *,
        dates: dict[str, str] | None = None,
        checkpoint=None,
    ) -> OrderSnapshot | None:
        if checkpoint:
            checkpoint()
        body: dict[str, object] = {"orderIds": [int(order_id)]}
        if dates:
            body["dates"] = dates
        rows = list(self.pages(body, campaigns=[account_id]))
        if not rows:
            return None
        if len(rows) != 1 or rows[0].order_id != order_id:
            raise OrderDataError("Yandex 返回了未请求的订单")
        return rows[0]

    def _lookback_single(
        self,
        account_id: str,
        order_id: str,
        *,
        cursor_end: date,
        checkpoint=None,
    ) -> OrderSnapshot | None:
        for _ in range(_LEGACY_LOOKBACK_WINDOWS):
            window_from = cursor_end - timedelta(days=_MAX_DATE_WINDOW_DAYS)
            row = self._fetch_single(
                account_id,
                order_id,
                dates={
                    "creationDateFrom": window_from.isoformat(),
                    "creationDateTo": cursor_end.isoformat(),
                },
                checkpoint=checkpoint,
            )
            if row is not None:
                return row
            cursor_end = window_from + timedelta(days=1)
        return None

    def read_order(self, event, *, known: OrderSnapshot | None = None, checkpoint=None):
        if event.account_id not in self.shops:
            raise OrderDataError("Yandex 订单不属于当前授权店铺")
        today = self._today()
        created_day = _parse_msk_date(known.created_at) if known is not None else None
        if created_day is None and isinstance(event.payload, dict):
            created_day = _parse_msk_date(str(event.payload.get("createdAt") or ""))
        if created_day is not None:
            age_days = (today - created_day).days
            if age_days > _DEFAULT_WINDOW_SAFE_DAYS:
                row = self._fetch_single(
                    event.account_id,
                    event.resource,
                    dates=_creation_window(created_day, created_day, today),
                    checkpoint=checkpoint,
                )
            else:
                row = self._fetch_single(event.account_id, event.resource, checkpoint=checkpoint)
                if row is None and (age_days < 0 or age_days > _DEFAULT_WINDOW_SAFE_DAYS - 3):
                    row = self._fetch_single(
                        event.account_id,
                        event.resource,
                        dates=_creation_window(created_day, created_day, today),
                        checkpoint=checkpoint,
                    )
            if row is None:
                raise OrderNotReadyError("Yandex 尚未返回所请求的订单")
            yield row
            return

        if known is not None:
            anchor = _legacy_anchor_date(known, today)
            if (today - anchor).days <= _DEFAULT_WINDOW_SAFE_DAYS:
                row = self._fetch_single(event.account_id, event.resource, checkpoint=checkpoint)
                if row is not None:
                    yield row
                    return
                cursor_end = today - timedelta(days=_MAX_DATE_WINDOW_DAYS - 1)
            else:
                cursor_end = min(anchor + timedelta(days=2), today + timedelta(days=1))
            row = self._lookback_single(
                event.account_id, event.resource, cursor_end=cursor_end, checkpoint=checkpoint
            )
            if row is None:
                raise OrderNotReadyError("Yandex 尚未返回所请求的订单")
            yield row
            return

        row = self._fetch_single(event.account_id, event.resource, checkpoint=checkpoint)
        if row is not None:
            yield row
            return
        if event.topic != "ORDER_CREATED":
            row = self._lookback_single(
                event.account_id,
                event.resource,
                cursor_end=today - timedelta(days=_MAX_DATE_WINDOW_DAYS - 1),
                checkpoint=checkpoint,
            )
            if row is not None:
                yield row
                return
        raise OrderNotReadyError("Yandex 尚未返回所请求的订单")

    def read(self, event):
        yield from self.read_order(event)

    def read_tracked(self, tracked, *, checkpoint=None):
        """按创建日期分窗并按接口上限合批回查默认 30 天窗口外的未终态订单。"""
        if not tracked:
            return
        for snap in tracked:
            if snap.account_id not in self.shops:
                raise OrderDataError("Yandex 订单不属于当前授权店铺")
        today = self._today()
        known_entries: list[tuple[date, OrderSnapshot]] = []
        legacy_entries: list[tuple[date, OrderSnapshot]] = []
        for snap in tracked:
            created_day = _parse_msk_date(snap.created_at)
            if created_day is not None:
                known_entries.append((created_day, snap))
            else:
                legacy_entries.append((_legacy_anchor_date(snap, today), snap))

        found_any = False
        unresolved: list[tuple[str, str]] = []

        for start_day, end_day, batch in _group_known_orders(known_entries):
            rows = self._fetch_batch(
                batch,
                dates=_creation_window(start_day, end_day, today),
                checkpoint=checkpoint,
            )
            found_keys = set()
            for row in rows:
                found_keys.add((row.account_id, row.order_id))
                found_any = True
                yield row
            for snap in batch:
                key = (snap.account_id, snap.order_id)
                if key not in found_keys:
                    unresolved.append(key)

        remaining: dict[tuple[str, str], tuple[OrderSnapshot, date, int]] = {}
        for anchor, snap in sorted(
            legacy_entries,
            key=lambda item: (item[0], item[1].account_id, item[1].order_id),
            reverse=True,
        ):
            key = (snap.account_id, snap.order_id)
            cursor_end = min(anchor + timedelta(days=2), today + timedelta(days=1))
            remaining[key] = (snap, cursor_end, _LEGACY_LOOKBACK_WINDOWS)

        while True:
            active = sorted(
                ((key, entry) for key, entry in remaining.items() if entry[2] > 0),
                key=lambda item: (item[1][1], item[0]),
                reverse=True,
            )
            if not active:
                break
            window_end = active[0][1][1]
            window_from = window_end - timedelta(days=_MAX_DATE_WINDOW_DAYS)
            min_cursor = window_from + timedelta(days=1)
            selected = [
                (key, entry)
                for key, entry in active
                if min_cursor < entry[1] <= window_end
            ][:_MAX_ORDER_IDS]
            batch = [entry[0] for _, entry in selected]
            rows = self._fetch_batch(
                batch,
                dates={
                    "creationDateFrom": window_from.isoformat(),
                    "creationDateTo": window_end.isoformat(),
                },
                checkpoint=checkpoint,
            )
            found_keys = set()
            for row in rows:
                found_keys.add((row.account_id, row.order_id))
                found_any = True
                yield row
            for key, (snap, _, windows_left) in selected:
                if key in found_keys:
                    remaining.pop(key, None)
                else:
                    remaining[key] = (snap, min_cursor, windows_left - 1)

        unresolved.extend(remaining.keys())
        if unresolved:
            raise OrderNotReadyError(
                "Yandex 尚未返回部分历史订单，其余订单已更新；未返回订单保留原快照。"
                if found_any
                else "Yandex 尚未返回所请求的订单"
            )

    def sync(self):
        from erp_web.marketplaces.yandex_http import fetch_yandex_shop_names

        self.shops = fetch_yandex_shop_names(self.store["api_token"], self.business, request=request_yandex_json)
        if not self.shops:
            raise OrderDataError("Yandex 当前企业没有可读取的店铺")
        if self.on_shops:
            self.on_shops(self.shops)
        # 官方 campaignIds 上限为 50，同一企业合批查询全部店铺。
        campaigns = list(self.shops)
        for start in range(0, len(campaigns), _MAX_CAMPAIGN_IDS):
            yield from self.pages({}, campaigns=campaigns[start:start + _MAX_CAMPAIGN_IDS])
