"""订单详情与人工采购流程；不发起采购平台下单或变更订单平台状态。"""

from __future__ import annotations

from collections import Counter

from erp_web.schemas.order_procurement import (
    CancelPurchaseRequest,
    OrderDetail,
    ProcurementComponent,
    ProcurementComponentProgress,
    ProcurementLine,
    ProcurementSource,
    RecordPurchaseRequest,
    SelectSourceRequest,
    SourceSelection,
    order_line_key,
    summarize_bundle_source,
)
from erp_web.schemas.orders import OrderView
from erp_web.stores.order_procurement_store import OrderProcurementStore, line_signature
from erp_web.services.order_source_resolution import resolve_source_selection


class OrderProcurementService:
    def __init__(
        self,
        store: OrderProcurementStore,
        accounts_provider,
        identity_provider,
        *,
        yandex_images_provider,
        identities_provider=None,
    ):
        self.store = store
        self.accounts_provider = accounts_provider
        self.identity_provider = identity_provider
        self.yandex_images_provider = yandex_images_provider
        self.identities_provider = identities_provider

    def _identity(self, platform: str, account_id: str = ""):
        try:
            return self.identity_provider(platform, account_id)
        except TypeError:
            return self.identity_provider(platform)

    def identities_for(self, platform: str, account_id: str = ""):
        if self.identities_provider is not None:
            values = self.identities_provider(platform, account_id)
            if values:
                return values
        single = self._identity(platform, account_id)
        return (single,) if single else ()

    def present_orders(self, orders: list[OrderView]) -> list[OrderView]:
        """为列表和详情补充图片及本地采购进度，不修改平台快照，不发起远端请求。"""
        tracking = self.store.tracking_summaries(orders)
        identities = {
            (order.platform, order.account_id): self.identities_for(order.platform, order.account_id)
            for order in orders
            if order.platform != "yandex"
        }
        yandex_ids = {}
        for order in orders:
            if order.platform == "yandex":
                yandex_ids.setdefault(order.account_id, set()).update(
                    line.remote_id for line in order.items if line.remote_id and line.remote_id == line.sku
                )
        yandex_images = {
            account: self.yandex_images_provider(account, ids)
            for account, ids in yandex_ids.items()
        }
        images = {}
        result = []
        for order in orders:
            lines = []
            for line in order.items:
                if order.platform == "yandex":
                    image = yandex_images[order.account_id].get(line.remote_id, "") if line.remote_id == line.sku else ""
                    lines.append(line.model_copy(update={"image_url": image}))
                    continue
                key = (order.platform, order.account_id, line.sku, line.remote_id, line.variant_id)
                if key not in images:
                    identity = identities.get((order.platform, order.account_id))
                    candidates = (
                        self.store.candidates(order.platform, identity, line)
                        if identity
                        else []
                    )
                    matches = {
                        (row.product_id, row.sku_id, row.image_url)
                        for row in candidates
                    }
                    images[key] = next(iter(matches))[2] if len(matches) == 1 else ""
                lines.append(line.model_copy(update={"image_url": images[key]}))
            result.append(order.model_copy(update={"items": lines, "purchase_tracking": tracking.get(order.id)}))
        return result

    def line_components_for_orders(self, orders: list[OrderView]) -> dict[str, dict[str, list[ProcurementComponent]]]:
        """批量解析订单各行的组合子件构成（优先已确认快照，其次默认绑定），供列表与筛选计算齐套进度。"""
        if not orders:
            return {}
        saved_map = self.store.saved_sources_many(orders)
        skus_by_scope: dict[tuple[str, str], set[str]] = {}
        for order in orders:
            for line in order.items:
                if line.sku:
                    skus_by_scope.setdefault((order.platform, order.account_id), set()).add(line.sku)
        bindings_by_scope: dict[tuple[str, str], dict[str, list]] = {}
        for (platform, account_id), skus in skus_by_scope.items():
            identity = self.identities_for(platform, account_id)
            bindings_by_scope[(platform, account_id)] = (
                self.store.list_sku_bindings_batch(platform, identity, sorted(skus))
                if identity
                else {}
            )
        result: dict[str, dict[str, list[ProcurementComponent]]] = {}
        for order in orders:
            counts = Counter(order_line_key(line) for line in order.items)
            order_comps: dict[str, list[ProcurementComponent]] = {}
            scoped_bindings = bindings_by_scope.get((order.platform, order.account_id), {})
            for line in order.items:
                key = order_line_key(line)
                if not key or counts[key] != 1:
                    continue
                selection = resolve_source_selection(
                    line,
                    key,
                    line_signature(line),
                    saved_map.get((order.id, key)),
                    scoped_bindings.get(line.sku, []),
                )
                if selection.components:
                    order_comps[key] = selection.components
            if order_comps:
                result[order.id] = order_comps
        return result

    def detail(self, order_id: str) -> dict:
        accounts = self.accounts_provider()
        order = self.present_orders([self.store.order(order_id, accounts)])[0]
        records = self.store.records(order_id, accounts)
        quantities, _ = self.store.purchased_quantities_for_records(records)
        counts = Counter(order_line_key(line) for line in order.items)
        lines = []
        identity = self.identities_for(order.platform, order.account_id)
        for line in order.items:
            key = order_line_key(line)
            sig = line_signature(line)
            selection = SourceSelection(line_key=key)
            purchased = 0
            comp_progress: list[ProcurementComponentProgress] = []
            candidates = []
            if not key or counts[key] != 1:
                selection.reason = "平台订单行缺少唯一身份，暂不能关联或记录采购"
            else:
                saved, _ = self.store.line_state(order_id, key, accounts)
                candidates = (
                    self.store.candidates(order.platform, identity, line)
                    if identity
                    else []
                )
                selection = resolve_source_selection(line, key, sig, saved, candidates)
                if selection.components:
                    for comp in selection.components:
                        req_qty = line.quantity * comp.quantity
                        bought = quantities[key, sig, comp.component_key]
                        comp_progress.append(
                            ProcurementComponentProgress(
                                component_key=comp.component_key,
                                source=comp.source,
                                unit_quantity=comp.quantity,
                                required_quantity=req_qty,
                                purchased_quantity=bought,
                                remaining_quantity=max(0, req_qty - bought),
                            )
                        )
                    purchased = min(cp.purchased_quantity // cp.unit_quantity for cp in comp_progress)
                else:
                    purchased = quantities[key, sig, ""]
            lines.append(
                ProcurementLine(
                    line=line,
                    selection=selection,
                    product_id=next(iter({c.product_id for c in candidates})) if len({c.product_id for c in candidates}) == 1 else "",
                    is_bundle=bool(comp_progress),
                    components=comp_progress,
                    purchased_quantity=purchased,
                    remaining_quantity=max(0, line.quantity - purchased),
                )
            )
        return OrderDetail(order=order, lines=lines, purchases=records).model_dump(mode="json")

    def select_source(self, body):
        request = SelectSourceRequest.model_validate(body)
        source = request.source
        components = request.components
        if request.candidate_id:
            detail = self.detail(request.order_id)
            line = next(
                (
                    row
                    for row in detail["lines"]
                    if row["selection"]["line_key"] == request.line_key
                ),
                None,
            )
            candidate = next(
                (
                    row
                    for row in (line or {}).get("selection", {}).get("candidates", [])
                    if row["id"] == request.candidate_id
                ),
                None,
            )
            if not candidate:
                raise ValueError("该来源不属于当前订单规格，请刷新后选择")
            source = ProcurementSource.model_validate(candidate["source"])
            raw_comps = candidate.get("bundle_components") or []
            components = [ProcurementComponent.model_validate(c) for c in raw_comps] if raw_comps else None
        elif components is not None:
            source = summarize_bundle_source(components)
        self.store.select(request, source, self.accounts_provider(), components=components)
        return self.detail(request.order_id)

    def record_purchase(self, body):
        request = RecordPurchaseRequest.model_validate(body)
        self.store.purchase(request, self.accounts_provider())
        return self.detail(request.order_id)

    def cancel_purchase(self, body):
        request = CancelPurchaseRequest.model_validate(body)
        self.store.cancel(request, self.accounts_provider())
        return self.detail(request.order_id)
