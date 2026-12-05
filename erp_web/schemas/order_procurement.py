"""订单采购契约：来源、销售规格关联与实际采购记录各自保留身份。"""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from erp_web.schemas.orders import OrderLine, OrderView, Platform
from erp_web.schemas.alibaba_orders import PurchaseProgressView
from erp_web.schemas.receiving_warehouse import ReceivingWarehouse


def safe_purchase_url(value: str) -> str:
    if not value:
        return ""
    parsed = HttpUrl(value)
    if parsed.username or parsed.password:
        raise ValueError("采购地址不能含登录凭据")
    return str(parsed)


class ProcurementSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supplier: str = Field(default="", max_length=200)
    source_platform: str = Field(default="", max_length=100)
    product_url: str = Field(max_length=2000)
    source_sku_id: str = Field(default="", max_length=200)
    source_offer_id: str = Field(default="", max_length=200)
    source_spec_id: str = Field(default="", max_length=200)
    purchase_block_reason: str = Field(default="", max_length=1000)
    specification: str = Field(min_length=1, max_length=1000)
    sku_url: str = Field(default="", max_length=2000)
    sku_url_verified: bool = False

    @model_validator(mode="after")
    def validate_links(self):
        self.product_url = safe_purchase_url(self.product_url)
        if not self.product_url:
            raise ValueError("请填写采购商品地址")
        self.sku_url = safe_purchase_url(self.sku_url)
        if self.sku_url_verified and (not self.sku_url or not self.source_sku_id):
            raise ValueError("确认规格直达链接时须同时填写来源 SKU 编号和链接")
        if (
            self.sku_url
            and urlsplit(self.product_url).hostname != urlsplit(self.sku_url).hostname
        ):
            raise ValueError("规格链接与采购商品地址须属于同一网站")
        return self


def component_identity(source: ProcurementSource) -> str:
    """为组合 SKU 的单个子件采购源生成稳定 16 位 hex 标识。"""
    parts = [
        source.product_url,
        source.source_offer_id,
        source.source_sku_id,
        source.source_spec_id,
        source.specification,
    ]
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def requirement_key(line_key: str, component_key: str = "") -> str:
    """统一需求项键：单品保持 line_key，组合子件为 line_key#component_key。"""
    cleaned_line = str(line_key or "").strip()
    cleaned_comp = str(component_key or "").strip()
    if not cleaned_line:
        return ""
    return f"{cleaned_line}#{cleaned_comp}" if cleaned_comp else cleaned_line


def summarize_bundle_source(components: list["ProcurementComponent"]) -> ProcurementSource:
    """从组合子件列表生成汇总 ProcurementSource（便于列表展示与全文检索）。"""
    if not components:
        raise ValueError("组合采购来源不能为空")
    first = components[0].source
    suppliers = " / ".join(dict.fromkeys(c.source.supplier for c in components if c.source.supplier))
    block_reason = next((c.source.purchase_block_reason for c in components if c.source.purchase_block_reason), "")
    spec_parts = [f"{c.source.specification}×{c.quantity}" for c in components]
    return ProcurementSource(
        supplier=suppliers[:200],
        source_platform=first.source_platform or "1688",
        product_url=first.product_url,
        source_sku_id="",
        source_offer_id=first.source_offer_id,
        source_spec_id="",
        purchase_block_reason=block_reason,
        specification=("组合：" + " + ".join(spec_parts))[:1000],
    )


def parse_saved_source_json(raw: str) -> tuple[ProcurementSource, list["ProcurementComponent"]]:
    """兼容解析 order_sources.source_json（单品对象或带 components 的组合对象）。"""
    data = json.loads(raw)
    if isinstance(data, dict) and isinstance(data.get("components"), list) and data["components"]:
        comps = [ProcurementComponent.model_validate(item) for item in data["components"]]
        summary = (
            ProcurementSource.model_validate(data["source"])
            if isinstance(data.get("source"), dict)
            else summarize_bundle_source(comps)
        )
        return summary, comps
    return ProcurementSource.model_validate(data), []


def serialize_saved_source_json(
    source: ProcurementSource,
    components: list["ProcurementComponent"] | None = None,
) -> str:
    """序列化 order_sources.source_json；单品保持原 JSON 格式不变。"""
    if not components:
        return source.model_dump_json()
    return json.dumps(
        {
            "source": source.model_dump(mode="json"),
            "components": [c.model_dump(mode="json") for c in components],
        },
        ensure_ascii=False,
    )


class ProcurementComponent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    component_key: str = Field(default="", max_length=80)
    source: ProcurementSource
    quantity: int = Field(gt=0, le=10000, strict=True)

    @model_validator(mode="after")
    def ensure_component_key(self):
        if not self.component_key:
            self.component_key = component_identity(self.source)
        return self


class ProcurementComponentProgress(BaseModel):
    component_key: str
    source: ProcurementSource
    unit_quantity: int = Field(gt=0)
    required_quantity: int = Field(ge=0)
    purchased_quantity: int = Field(ge=0)
    remaining_quantity: int = Field(ge=0)


class PurchaseAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    line_key: str = Field(min_length=1, max_length=120)
    line_signature: str = ""
    component_key: str = Field(default="", max_length=80)
    quantity: int = Field(gt=0, strict=True)


class SalesSkuBinding(BaseModel):
    id: str = ""
    platform: Platform
    store_identity: str
    seller_sku: str
    remote_id: str = ""
    variant_id: str = ""
    product_id: str = ""
    draft_id: str = ""
    sku_id: str = ""
    source: ProcurementSource
    bundle_components: list[ProcurementComponent] = Field(default_factory=list)
    publication_id: str = ""
    image_url: str = ""
    origin: Literal["publish", "alibaba_api"] = "publish"
    scope: Literal["store", "master"] = "store"
    master_sku: str = ""
    is_default: bool = False
    updated_at: str = ""

    @property
    def identity(self) -> str:
        # 发布记录号及运营元字段不参与身份；同一销售 SKU 与同一采购规格只保留一条映射。
        data = self.model_dump(exclude={"publication_id", "id", "image_url", "origin", "scope", "master_sku", "is_default", "updated_at"})
        # 空的新字段不改变历史关联 ID，避免升级后出现重复候选。
        if not data.get("bundle_components"):
            data.pop("bundle_components", None)
        if not data["source"].get("source_spec_id") or not data["source"].get("purchase_block_reason"):
            data["source"].pop("purchase_block_reason", None)
        for field in ("source_offer_id", "source_spec_id"):
            if not data["source"].get(field):
                data["source"].pop(field, None)
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()


class SourceSelection(BaseModel):
    line_key: str
    revision: int = 0
    status: Literal["unmatched", "matched", "ambiguous", "confirmed"] = "unmatched"
    source: ProcurementSource | None = None
    components: list[ProcurementComponent] = Field(default_factory=list)
    candidates: list[SalesSkuBinding] = Field(default_factory=list)
    reason: str = ""


class PurchaseItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    line_key: str = ""
    component_key: str = ""
    product_id: str = ""
    sku: str = ""
    title: str = ""
    quantity: int = Field(gt=0, strict=True)
    source: ProcurementSource | None = None
    image_url: str = ""
    allocations: list[PurchaseAllocation] = Field(default_factory=list)
    allocation_mismatch: bool = False


class PurchaseItem(PurchaseItemInput):
    id: str
    line_signature: str = ""


class PurchaseRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receiving_warehouse: ReceivingWarehouse | None = None
    id: str
    request_id: str
    source_platform: str
    purchase_order_number: str
    items: list[PurchaseItem] = Field(default_factory=list)
    note: str = ""
    created_at: str
    status: Literal["purchased", "cancelled"] = "purchased"
    cancelled_at: str = ""
    progress: PurchaseProgressView | None = None


class ProcurementLine(BaseModel):
    line: OrderLine
    selection: SourceSelection
    product_id: str = ""
    is_bundle: bool = False
    components: list[ProcurementComponentProgress] = Field(default_factory=list)
    purchased_quantity: int = 0
    remaining_quantity: int = 0


class OrderDetail(BaseModel):
    ok: bool = True
    order: OrderView
    lines: list[ProcurementLine]
    purchases: list[PurchaseRecord] = Field(default_factory=list)


class SelectSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1)
    line_key: str = Field(min_length=1)
    revision: int = Field(ge=0)
    candidate_id: str = ""
    source: ProcurementSource | None = None
    components: list[ProcurementComponent] | None = None

    @model_validator(mode="after")
    def one_source(self):
        provided = sum((bool(self.candidate_id), self.source is not None, self.components is not None))
        if provided != 1:
            raise ValueError("请选择一个已发布来源，或明确填写单品/组合采购来源")
        if self.components is not None:
            if not self.components or sum(c.quantity for c in self.components) < 2:
                raise ValueError("组合采购来源至少包含 2 件子商品")
            keys = [c.component_key for c in self.components]
            if len(set(keys)) != len(keys):
                raise ValueError("组合采购来源包含重复子件规格")
        return self


class PurchaseRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    order_id: str = Field(min_length=1)
    source_platform: str = Field(min_length=1, max_length=100)
    purchase_order_number: str = Field(min_length=1, max_length=200)
    items: list[PurchaseItemInput] = Field(default_factory=list, max_length=500)
    note: str = Field(default="", max_length=2000)
    receiving_warehouse: ReceivingWarehouse | None = None


class RecordPurchaseRequest(PurchaseRegistration):
    request_id: str = Field(min_length=1, max_length=100)


class CancelPurchaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str = Field(min_length=1)
    record_id: str = Field(min_length=1)


def order_line_key(line: OrderLine) -> str:
    # SKU 身份跨首次补全远端字段保持稳定；同订单重复 SKU 由服务明确拒绝猜测。
    parts = (
        [line.sku, line.variant_id]
        if line.sku
        else [line.line_id, line.remote_id, line.variant_id]
    )
    if not any(parts):
        return ""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


class ResolveAlibabaSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=4000)


class SkuTargetRef(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    remote_id: str = Field(default="", max_length=200)
    variant_id: str = Field(default="", max_length=200)


class QuerySkuSourcesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[SkuTargetRef] = Field(min_length=1, max_length=200)


class BindSkuSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    remote_id: str = Field(default="", max_length=200)
    variant_id: str = Field(default="", max_length=200)
    resolve_id: str = Field(min_length=1, max_length=120)
    source_sku_id: str = Field(min_length=1, max_length=200)
    set_default: bool = True
    shared_across_platforms: bool = True
    master_sku: str = Field(default="", max_length=200)
    order_id: str = Field(default="", max_length=200)
    line_key: str = Field(default="", max_length=120)
    revision: int | None = Field(default=None, ge=0)


class BindSkuBundleItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_sku_id: str = Field(min_length=1, max_length=200)
    quantity: int = Field(ge=1, le=1000, strict=True)


class BindSkuBundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    remote_id: str = Field(default="", max_length=200)
    variant_id: str = Field(default="", max_length=200)
    resolve_id: str = Field(min_length=1, max_length=120)
    items: list[BindSkuBundleItem] = Field(min_length=1, max_length=20)
    set_default: bool = True
    shared_across_platforms: bool = True
    master_sku: str = Field(default="", max_length=200)
    order_id: str = Field(default="", max_length=200)
    line_key: str = Field(default="", max_length=120)
    revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_items(self):
        ids = [item.source_sku_id for item in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("组合绑定不能重复选择同一 1688 规格")
        if sum(item.quantity for item in self.items) < 2:
            raise ValueError("组合绑定总件数至少为 2 件")
        return self


class SetDefaultSkuSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    remote_id: str = Field(default="", max_length=200)
    variant_id: str = Field(default="", max_length=200)
    binding_id: str = Field(min_length=1, max_length=120)
    scope: Literal["store", "master"] = "store"
    shared_across_platforms: bool = False
    master_sku: str = Field(default="", max_length=200)
    order_id: str = Field(default="", max_length=200)
    line_key: str = Field(default="", max_length=120)
    revision: int | None = Field(default=None, ge=0)


class RemoveSkuSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    binding_id: str = Field(min_length=1, max_length=120)
    scope: Literal["store", "master"] = "store"
    master_sku: str = Field(default="", max_length=200)


class LinkMasterSkuRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform: Platform
    account_id: str = Field(default="", max_length=200)
    seller_sku: str = Field(min_length=1, max_length=200)
    master_sku: str = Field(default="", max_length=200)
