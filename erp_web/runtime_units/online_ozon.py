"""Ozon 只读同步边界；未经完整官方 Schema 核验的写操作不对用户开放。"""
from __future__ import annotations

from typing import Any
from erp_web.marketplaces.config_http import request_ozon_json
from erp_web.runtime_units.online_ozon_read import read_batch, reconcile_ozon_missing, sync_ozon, sync_ozon_hot
from erp_web.runtime_units.online_ozon_snapshot import CONTRACT_BLOCK
from erp_web.runtime_units.online_product_status import ozon_status
from erp_web.schemas.online_products import OnlineListing

API = "https://api-seller.ozon.ru"


class OzonOnlineAdapter:
    platform = "ozon"

    def __init__(self, config: dict[str, Any]):
        self.config = config[self.platform]
        self.account_id = str(self.config.get("client_id") or "")
        self.key = str(self.config.get("api_key") or "")
        if not self.account_id or not self.key:
            raise ValueError("请先配置 Ozon Client ID 和 API Key")

    def request(self, path: str, body: dict[str, Any]):
        return request_ozon_json("POST", API+path, self.account_id, self.key, body)

    def sync(self, ids=None, *, catalog="current"):
        if catalog != "current":
            raise ValueError("该平台暂不支持单独同步归档目录")
        return sync_ozon(self, ids)

    def sync_hot(self, ids: list[str]):
        """热数据快刷：跳过全店 /v3/product/list 目录扫描，直接按批并发刷新已有商品详情与价格。"""
        return sync_ozon_hot(self, ids)

    def reconcile_missing(self, remote_ids: list[str], *, catalog: str = "current") -> tuple[list[str], dict[str, bool]]:
        return reconcile_ozon_missing(self, remote_ids)

    def read_status(self, listing):
        return ozon_status(self, listing)

    def read(self, remote_id: str) -> OnlineListing:
        batch = read_batch(self, [remote_id])
        if batch.errors:
            raise ValueError(batch.errors[remote_id])
        return batch.listings[0]

    def read_many(self, remote_ids: list[str]):
        """按 Ozon 批量详情与价格接口读取，不逐件循环下载。"""
        from erp_web.schemas.online_products import OnlineSyncBatch
        targets = list(dict.fromkeys(str(sku) for sku in remote_ids if sku))
        if not targets:
            return OnlineSyncBatch("details")
        return read_batch(self, targets, phase="details")

    def write(self, *_args, **_kwargs):
        raise ValueError(CONTRACT_BLOCK)


    def confirmation_details(self, listing, operation, receipt, scope=""):
        raise ValueError("Ozon 写入契约尚未核验，不存在可确认的修改")
