"""页面与 Agent 共用的只读业务数据契约。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from .product_facts import Identity


class DataModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class NoDataParameters(DataModel):
    pass


class QuotaParameters(DataModel):
    entry_member_id: str = Field(default='', max_length=256)
    entry_offset: int = Field(default=0, ge=0, le=2_147_483_647)
    entry_limit: int = Field(default=500, ge=1, le=500)


class VideoTaskParameters(DataModel):
    product_id: Identity
    draft_id: str = Field(default="", max_length=160)
    task_id: str = Field(default="", pattern=r"^[0-9a-f]{32}$")
    pool_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=30, ge=1, le=200)


class VideoProjectParameters(DataModel):
    product_id: Identity
    project_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class DraftDataParameters(DataModel):
    draft_id: str = Field(min_length=1, max_length=160)


class DraftImageSetParameters(DraftDataParameters):
    batch_id: str = Field(default='', max_length=200)


class PricingDataParameters(DraftDataParameters):
    sku_id: str = Field(default='', max_length=160)
    target_key: str = Field(default='', max_length=80)
    preview_id: str = Field(default='', max_length=80)


class BundleSimulationDataParameters(DraftDataParameters):
    simulation_id: str = Field(default='', max_length=80)
    target_key: str = Field(default='', max_length=80)
    candidate_id: str = Field(default='', max_length=80)


class ProductDataParameters(DataModel):
    product_id: Identity
    sku_ids: list[Identity] | None = Field(
        default=None, min_length=1, max_length=1000,
        description="只补读指定 SKU，省略时读取该商品全部适用规格。",
    )

    @field_validator("sku_ids", mode="before")
    @classmethod
    def single_query_value(cls, value):
        # 页面查询中只传一次 sku_ids 时，HTTP 适配器交付单个字符串。
        return [value] if isinstance(value, str) else value

    def selected_sku_ids(self, available) -> set[str]:
        ids = set(available)
        if self.sku_ids is None:
            return ids
        selected = set(self.sku_ids)
        if len(selected) != len(self.sku_ids) or not selected <= ids:
            raise ValueError("指定的 SKU 重复或不在该商品可查询范围内，请核对 sku_ids。")
        return selected


class CatalogParameters(DataModel):
    page: int | None = Field(default=None, ge=1)
    per_page: int = Field(default=50, ge=1, le=200)
    q: str = Field(default='', max_length=500)
    platform: str = Field(default='', max_length=80)
    sort: Literal['updated', 'created', 'title'] | None = None
    direction: Literal['asc', 'desc'] | None = None

    def for_catalog_read(self):
        # 目录已有 offset/limit，保留筛选，取消 HTTP 视图的切片。
        return self.model_copy(update={'page': None}) if self.view == 'list' else self


class ProductIndexParameters(CatalogParameters):
    stage: Literal['all', 'unclaimed', 'claimed', 'published'] = 'all'
    collect: Literal['all', 'collected', 'not_collected'] = 'all'
    view: Literal['full', 'list'] = 'full'


class DraftIndexParameters(CatalogParameters):
    view: Literal['full', 'list'] = 'full'
    prep: Literal['all', 'category_forbidden', 'ready_to_publish', 'preparing', 'needs_confirmation', 'not_ready', 'pending'] = 'all'
    scope: Literal['active', 'unpublished', 'publishing', 'publish_failed', 'published', 'archived', 'all'] = 'active'


class DashboardAnalyticsParameters(DataModel):
    days: int = Field(default=14, ge=7, le=30)
    time_zone: str = Field(default='UTC', max_length=64)


class DataCatalogRequest(DataModel):
    keyword: str = Field(default='', max_length=100)
    resource: str = Field(default='', max_length=100, description='指定资源时返回其参数 Schema 和默认字段。')
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)


class DataReadRequest(DataModel):
    resource: str = Field(min_length=1, max_length=100)
    params: dict[str, JsonValue] = Field(default_factory=dict, description='资源定位参数；按目录 parameter_hints 可直接读取，只有参数不明确时才获取完整 Schema。')
    path: str = Field(default='', max_length=300, description='留空读取默认集合，$ 为根；点路径展开字段/下标，含点号的键用 JSON Pointer，例如 /global.chat/model_id。')
    fields: list[str] = Field(default_factory=list, max_length=30, description='返回字段，用原字段路径作为结果键；例如 fields=["a.b"] 时按 row["a.b"] 取值。留空使用默认摘要，path 非空时读取该处完整内容。')
    filters: dict[str, JsonValue] = Field(default_factory=dict, description='对集合按字段精确匹配，支持点分隔路径。')
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=10, ge=1, le=50)


class DataResourceInfo(DataModel):
    name: str
    description: str
    default_path: str
    default_fields: list[str]
    permission: str
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    parameter_hints: dict[str, JsonValue] = Field(default_factory=dict)


class DataCatalogResult(DataModel):
    resources: list[DataResourceInfo]
    total: int = 0
    next_offset: int | None = None


class DataReadResult(DataModel):
    resource: str
    path: str
    data: JsonValue
    total: int
    offset: int
    next_offset: int | None = Field(default=None, description='同一查询可继续的下一位置。为空且 limited=true 时，按 notice 在当前 offset 缩小字段后读取。')
    available_fields: list[str] = Field(default_factory=list)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    limited: bool = False
    notice: str = ''
    max_chars: int = 12000


__all__ = ['QuotaParameters', 'DashboardAnalyticsParameters', 'DataCatalogRequest', 'DataCatalogResult', 'DataReadRequest', 'DataReadResult', 'DataResourceInfo',
           'DraftDataParameters', 'DraftImageSetParameters', 'DraftIndexParameters', 'NoDataParameters', 'PricingDataParameters', 'ProductDataParameters', 'ProductIndexParameters']


class CatalogSelection(DataModel):
    kind: Literal['products', 'drafts']
    ids: list[str] = Field(min_length=1, max_length=5000)
    query: dict[str, JsonValue]
    delete_product: bool = False


class CatalogConfirmation(DataModel):
    query: dict[str, JsonValue]
    version: str = Field(min_length=64, max_length=64)
