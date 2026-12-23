"""Yandex 在线目录、店铺价格、库存、停售及账号归档适配。"""
from __future__ import annotations

from copy import deepcopy
from functools import cached_property
from typing import Any

from erp_web.product_model.yandex_warranty_model import compile_yandex_guarantee_period

from erp_web.runtime_units.online_change_confirmation import yandex_change

from erp_web.marketplaces import yandex_http as api
from erp_web.marketplaces.yandex_currency import yandex_wire_currency
from erp_web.schemas.online_products import OnlineListing
from erp_web.runtime_units.online_yandex_read import catalog_pages, hidden_ids, read_batch, sync_yandex, sync_yandex_hot
from erp_web.runtime_units.online_product_status import yandex_status
from erp_web.runtime_units.category_catalog import get_category_catalog
from erp_web.product_model.online_attribute_model import merge_yandex_attributes, yandex_category_id
from erp_web.product_model.online_operation_model import (
    YANDEX_TEXT_CONTENT_BATCH_LIMIT,
    is_pure_text_content_changes,
)
from erp_web.product_model.online_scope_model import yandex_campaign_id
from erp_web.runtime_units.publish_yandex import map_yandex_publish_error


class YandexOnlineAdapter:
    platform = "yandex"
    # 严禁将 content 加入共享 changes 的 batch_limits；纯文本内容使用独立 per-SKU 合批入口 write_text_content_batch。
    batch_limits = {"sale_state": 500, "archive": 200}
    text_content_batch_limit = YANDEX_TEXT_CONTENT_BATCH_LIMIT

    def __init__(self, config: dict[str, Any]):
        self.config = config[self.platform]
        self.token = str(self.config.get("api_token") or "")
        self.business = str(self.config.get("business_id") or "")
        self.campaign = str(self.config.get("campaign_id") or "")
        if not self.token or not self.business or not self.campaign:
            raise ValueError("请先验证 Yandex 店铺授权")
        self.account_id = self.business+":"+self.campaign
        self.mode = str(self.config.get("stock_update_mode") or "none")
        if self.mode == "none" and str(self.config.get("placement_type") or "").upper() == "FBY":
            self.mode = "platform_warehouses"
        self._settings_loader = None
        self._warehouses_loader = None

    def _fetch_settings_raw(self):
        return api.fetch_yandex_business_settings(self.token, self.business)

    def _fetch_warehouses_raw(self):
        return api.fetch_yandex_partner_warehouses(self.token, self.business) if self.mode == "business" else []

    @cached_property
    def settings(self):
        loader = getattr(self, "_settings_loader", None)
        if callable(loader):
            return loader()
        return self._fetch_settings_raw()

    @cached_property
    def warehouses(self):
        if self.mode != "business":
            return []
        loader = getattr(self, "_warehouses_loader", None)
        if callable(loader):
            return loader()
        return self._fetch_warehouses_raw()

    def request(self, path: str, body=None, *, query=None, method="POST"):
        return api.request_yandex_json(method, path, self.token, body, query=query)

    def shop_names(self) -> dict[str, str]:
        """按账号合批读取店名，列表提示与仓库名称分别取值。"""
        return api.fetch_yandex_shop_names(self.token, self.business,
            request=lambda method, path, token, **kwargs: self.request(path, method=method, **kwargs))

    def attribute_names(self, category_id: str):
        """一次适配器运行中按类目共用名称查询；定义仍由 Catalog 缓存管理。"""
        if not hasattr(self, "_attribute_names"):
            self._attribute_names = {}
        if category_id not in self._attribute_names:
            try:
                definition = get_category_catalog().attribute_definitions("yandex", category_id, site="global")
                self._attribute_names[category_id] = ({a.id: a.name for a in (*definition.required, *definition.optional)}, "")
            except Exception as exc:
                # 名称查询失败不丢失已读到的属性值和卡片反馈，也不伪装成名称已加载。
                self._attribute_names[category_id] = ({}, f"读取属性名称失败：{exc}")
        return self._attribute_names[category_id]

    def sync(self, ids=None, *, catalog="current"):
        return sync_yandex(self, ids, catalog=catalog)

    def sync_hot(self, ids: list[str]):
        """热数据快刷：只批量刷新已有 SKU 的价格、可售库存和销售状态，不重新拉取目录图文。"""
        return sync_yandex_hot(self, ids)

    def read_sales(self, ids):
        """只读当前页的销售数据，商品身份由已保存的刊登提供。"""
        return read_batch(self, [{"offer": {"offerId": sku}} for sku in ids], {}, scope="sales")

    def read_status(self, listing):
        return yandex_status(self, listing)

    def read(self, remote_id: str) -> OnlineListing:
        # 修改前与回读确认始终读取当下事实，不复用同步期间的缓存。
        mappings = [row for page in catalog_pages(self, [remote_id]) for row in page]
        if not mappings:
            raise ValueError("Yandex 平台未找到该商品，可能已在商家后台删除，请同步目录清理")
        if len(mappings) != 1 or mappings[0]["offer"]["offerId"] != remote_id:
            raise ValueError("Yandex 目录商品身份无法确认")
        result = read_batch(self, mappings, hidden_ids(self, remote_id))
        if result.errors:
            raise ValueError(result.errors.get(remote_id) or "Yandex 商品读取不完整")
        return result.listings[0]

    def reconcile_missing(self, remote_ids: list[str], *, catalog: str) -> tuple[list[str], dict[str, bool]]:
        """全量目录对账二次复核：按 offerIds 批量核实缺失 SKU 是已删除还是已切换归档目录。"""
        if not remote_ids:
            return [], {}
        found: dict[str, bool] = {}
        for page in catalog_pages(self, remote_ids, catalog=None):
            for row in page:
                offer = row.get("offer", {})
                sku = offer.get("offerId")
                if sku:
                    found[sku] = offer.get("archived") is True
        expected_archived = catalog == "archived"
        removed = [sku for sku in remote_ids if sku not in found]
        moved = {sku: archived for sku, archived in found.items() if archived is not expected_archived}
        return removed, moved

    def read_confirmation(self, listing, request):
        return yandex_change(self, listing, request)

    def read_many(self, remote_ids):
        """目标目录和详情按平台批量接口校验，不逐个 SKU 重复下载。"""
        from erp_web.schemas.online_products import OnlineSyncBatch
        targets = list(dict.fromkeys(str(sku) for sku in remote_ids if sku))
        result = OnlineSyncBatch("details")
        if not targets:
            return result
        for batch in sync_yandex(self, targets, catalog=None, full=True):
            if batch.phase == "details":
                result.listings.extend(batch.listings)
                result.errors.update(batch.errors)
        return result

    def write_batch(self, listings, operation, scope, changes):
        ids = [row.remote_id for row in listings]
        if operation not in self.batch_limits or not 1 <= len(ids) <= self.batch_limits[operation] or len(set(ids)) != len(ids):
            raise ValueError("Yandex 批量操作或数量无效")
        try:
            if operation == "sale_state":
                campaigns = {yandex_campaign_id(row, scope) for row in listings}
                if len(campaigns) != 1:
                    raise ValueError('批量停售只能操作同一个仓库店铺')
                campaign = campaigns.pop()
                suffix = "" if changes["state"] == "paused" else "/delete"
                receipt = self.request(f"/v2/campaigns/{campaign}/hidden-offers{suffix}", {"hiddenOffers": [{"offerId": sku} for sku in ids]})
                return {sku: deepcopy(receipt) for sku in ids}
            action = "archive" if changes["archived"] else "unarchive"
            receipt = self.request(f"/v2/businesses/{self.business}/offer-mappings/{action}", {"offerIds": ids})
            if receipt.get("status") != "OK":
                return {sku: deepcopy(receipt) for sku in ids}
            result = receipt.get("result", {})
            if not isinstance(result, dict):
                raise ValueError("Yandex 归档回执结果格式无效，结果需核对")
            key = "notArchivedOffers" if changes["archived"] else "notUnarchivedOfferIds"
            rejected = result.get(key)
            # 官方允许失败清单为 null；其他非列表值不能当作全部成功。
            if rejected is None:
                rejected = []
            if not isinstance(rejected, list):
                raise ValueError("Yandex 归档失败清单格式无效，结果需核对")
            failures = {}
            for row in rejected:
                sku = row.get("offerId") if changes["archived"] and isinstance(row, dict) else row if not changes["archived"] else None
                if not isinstance(sku, str) or sku not in ids or sku in failures:
                    raise ValueError("Yandex 归档回执商品身份不一致，结果需核对")
                failures[sku] = row
            return {sku: {**receipt, "result": {key: [failures[sku]] if sku in failures else []}} for sku in ids}
        except api.YandexApiError as exc:
            if exc.http_status == 200:
                exc.details["definitively_rejected"] = True
            raise

    def write_text_content_batch(
        self,
        items: list[tuple[OnlineListing, dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        """同一账号下按 offerId 绑定各自独立的 title/description 合批提交 offer-mappings/update。

        不共用单份 changes，绝不覆盖其他 SKU 文本；图片、属性与保修期仍走独立单件路径。
        """
        if not 1 <= len(items) <= self.text_content_batch_limit:
            raise ValueError(f"Yandex 纯文本批量写入数量必须在 1–{self.text_content_batch_limit} 之间")
        ids: list[str] = []
        offer_mappings: list[dict[str, Any]] = []
        for listing, changes in items:
            if not is_pure_text_content_changes(changes):
                raise ValueError("Yandex 纯文本批量写入仅允许独立 title/description 字段，图片与属性须走单件校验路径")
            sku = listing.remote_id
            ids.append(sku)
            offer: dict[str, Any] = {"offerId": sku}
            if "title" in changes:
                offer["name"] = changes["title"]
            if "description" in changes:
                offer["description"] = changes["description"]
            offer_mappings.append({"offer": offer})
        if len(set(ids)) != len(ids):
            raise ValueError("Yandex 纯文本批量写入不能包含重复 SKU")

        def _error_receipt_for_sku(sku: str, exc: api.YandexApiError) -> dict[str, Any]:
            mapped = map_yandex_publish_error(exc, offer_id=sku)
            entry: dict[str, Any] = {
                "code": mapped.get("error_code") or exc.code,
                "message": mapped.get("summary") or str(exc),
                "offer_id": sku,
            }
            if "batch_rejected_by_offer_ids" in mapped:
                entry["batch_rejected_by_offer_ids"] = list(mapped["batch_rejected_by_offer_ids"])
            receipt_row: dict[str, Any] = {
                "status": "ERROR",
                "errors": [entry],
                "error_code": entry["code"],
                "summary": entry["message"],
                "field_errors": mapped.get("field_errors") or {},
            }
            if "batch_rejected_by_offer_ids" in mapped:
                receipt_row["batch_rejected_by_offer_ids"] = list(mapped["batch_rejected_by_offer_ids"])
            return receipt_row

        try:
            receipt = self.request(
                f"/v2/businesses/{self.business}/offer-mappings/update",
                {"offerMappings": offer_mappings},
            )
        except api.YandexApiError as exc:
            if exc.http_status == 200:
                exc.details["definitively_rejected"] = True
            definite_validation_reject = (
                exc.http_status == 200
                or (exc.http_status in (400, 422) and bool(exc.errors))
            )
            if definite_validation_reject:
                return {sku: _error_receipt_for_sku(sku, exc) for sku in ids}
            raise

        if not isinstance(receipt, dict):
            raise ValueError("Yandex 批量内容更新回执格式无效，结果需核对")

        results_raw = receipt.get("results") if isinstance(receipt.get("results"), list) else []
        by_offer: dict[str, dict[str, Any]] = {}
        for row in results_raw:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("offerId") or row.get("offer_id") or "").strip()
            if oid and oid in ids:
                by_offer[oid] = row

        if receipt.get("status") == "OK":
            per_sku: dict[str, dict[str, Any]] = {}
            for sku in ids:
                row = by_offer.get(sku)
                if row is None:
                    per_sku[sku] = {"status": "OK", "results": []}
                else:
                    row_errors = [item for item in (row.get("errors") or []) if item]
                    per_sku[sku] = {
                        "status": "ERROR" if row_errors else "OK",
                        "results": [deepcopy(row)],
                        **({"errors": deepcopy(row_errors)} if row_errors else {}),
                    }
            return per_sku

        # 兼容测试替身或非抛出路径返回的 status=ERROR 顶层响应，按同一归属规则拆分逐 SKU 回执。
        normalized_errors: list[dict[str, Any]] = []
        for row in results_raw:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("offerId") or row.get("offer_id") or "").strip()
            for err in row.get("errors") or []:
                if isinstance(err, dict):
                    normalized_errors.append({**err, **({"offer_id": oid} if oid else {})})
        for err in receipt.get("errors") or []:
            if isinstance(err, dict):
                normalized_errors.append(dict(err))
        synthetic_exc = api.YandexApiError(
            "YANDEX_BUSINESS_ERROR",
            "Yandex 批量内容更新被拒绝",
            http_status=200,
            errors=normalized_errors,
        )
        return {sku: _error_receipt_for_sku(sku, synthetic_exc) for sku in ids}

    def write(self, listing: OnlineListing, operation: str, scope: str, changes: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._write(listing, operation, scope, changes)
        except api.YandexApiError as exc:
            # 唯一 HTTP 客户端将 200 + ERROR/FAILED 转为类型化业务拒绝。
            if exc.http_status == 200:
                exc.details["definitively_rejected"] = True
            raise

    def _write(self, listing: OnlineListing, operation: str, scope: str, changes: dict[str, Any]) -> dict[str, Any]:
        if operation in self.batch_limits:
            return self.write_batch([listing], operation, scope, changes)[listing.remote_id]
        if operation == "price":
            campaign = yandex_campaign_id(listing, scope) if scope != 'business' else ''
            raw = (listing.snapshot["default_price"] if scope == "business" else
                   listing.snapshot.get('campaigns', {}).get(campaign, listing.snapshot.get('campaign', {})).get('campaignPrice', {}))
            price = {k: raw[k] for k in ("discountBase", "vat", "minimumForBestseller") if k in raw and (scope != "business" or k != "vat")}
            price.update(value=float(changes["amount"]), currencyId=yandex_wire_currency(changes["currency"]))
            return api.update_yandex_price(self.token, business_id=self.business if scope=="business" else "", campaign_id=campaign, offers=[{"offerId":listing.remote_id,"price":price}])
        if operation == "stock":
            return api.update_yandex_stock(self.token, mode=self.mode, business_id=self.business, campaign_id=self.campaign,
                warehouse_ids=[scope] if self.mode=="business" else None, offer_id=listing.remote_id, count=changes["quantity"])
        payload = deepcopy(changes)
        if "guarantee_period" in payload:
            payload["guaranteePeriod"] = compile_yandex_guarantee_period(payload.pop("guarantee_period"))
            if payload["guaranteePeriod"] is None:
                raise ValueError("请填写要提交的 Yandex 保修期限")
        if "title" in payload:
            payload["name"] = payload.pop("title")
        if "attributes" in payload:
            payload["parameterValues"] = merge_yandex_attributes(listing.content.get("attributes", []), payload.pop("attributes"))
            payload["marketCategoryId"] = int(yandex_category_id(listing))
        return api.update_yandex_offer_mapping(self.token, self.business, {"offerId":listing.remote_id, **payload})


    def confirmation_details(self, listing, operation, receipt, scope=""):
        if operation == "price":
            rows = api.fetch_yandex_price_quarantine(self.token, business_id=self.business if scope == "business" else "",
                campaign_id=yandex_campaign_id(listing, scope) if scope != "business" else "", offer_ids=[listing.remote_id])
            return {"pending": False, "needs_attention": bool(rows), "errors": [], "quarantine": rows,
                    "note": "价格进入平台隔离区，尚未确认生效；请先在平台处理价格审核" if rows else ""}
        if operation != "content":
            return {"pending": False, "errors": []}
        card = listing.snapshot.get("card", {})
        status = card.get("cardStatus")
        errors = card.get("errors") or []
        if status in ("HAS_CARD_CAN_UPDATE_ERRORS", "NO_CARD_ERRORS") and not errors:
            errors = [{"message": "平台未接受卡片修改", "status": status}]
        return {"pending": status not in ("HAS_CARD_CAN_UPDATE", "HAS_CARD_CAN_NOT_UPDATE", "HAS_CARD_CAN_UPDATE_ERRORS", "NO_CARD_ERRORS"),
                "errors": errors, "card_status": status, "warnings": card.get("warnings") or []}
