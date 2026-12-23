from __future__ import annotations

"""确定性发布校验与确认后队列提交的领域契约。"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True)]


class ProductPublishValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""


class ProductPublishValidateBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_ids: list[
        Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    ] = Field(min_length=1, max_length=100, description="待批量执行只读发布校验的草稿 ID 列表。")
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    include_sku_summaries: bool = Field(
        default=False,
        description="默认省略逐 SKU 摘要列表以保持批量预检紧凑；仅需逐 SKU 售价/库存明细时设为 true。",
    )


class PublishIssueSku(BaseModel):
    """预检问题涉及的实际规格；与问题原因分开保存，便于汇总和定位。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sku_id: str
    sku: str
    name: str = ""


class PublishRelatedIssue(BaseModel):
    """一条确定性校验；作为关联说明时保留规则身份与处理建议。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: Annotated[TrimmedText, StringConstraints(max_length=120)] = ""
    field: Annotated[TrimmedText, StringConstraints(max_length=255)] = ""
    message: Annotated[TrimmedText, StringConstraints(max_length=1000)]
    severity: Literal["error", "warning"]
    next_action: Annotated[TrimmedText, StringConstraints(max_length=1000)] = ""


class PublishValidationIssue(PublishRelatedIssue):
    affected_sku_ids: list[str] = Field(default_factory=list, validation_alias=AliasChoices("affected_sku_ids", "affected_skus"))
    affected_asset_ids: list[str] = Field(default_factory=list)
    related_issues: list[PublishRelatedIssue] = Field(default_factory=list)

    @field_validator("affected_sku_ids", mode="before")
    @classmethod
    def read_legacy_sku_identities(cls, value: Any) -> list[str]:
        """旧持久化规格详情可读；新回执只携带去重身份，不重复商品资料。"""
        identities = []
        for item in value or []:
            if isinstance(item, PublishIssueSku):
                identities.append(item.sku_id)
            elif isinstance(item, dict):
                identities.append(item.get("sku_id", ""))
            else:
                identities.append(item)
        return list(dict.fromkeys(identities))


class ProductPublishDestination(BaseModel):
    """审批与预检摘要中的实际 marketplace operation 及销售条件。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    site_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]
    logistic_type: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=80),
    ]
    price: TrimmedText | float | None = None
    net_proceeds: TrimmedText | float | None = None
    listing_type_id: (
        Annotated[
            TrimmedText,
            StringConstraints(max_length=80),
        ]
        | None
    ) = None
    status: (
        Annotated[
            TrimmedText,
            StringConstraints(max_length=80),
        ]
        | None
    ) = None
    free_shipping: bool | None = None
    sale_terms: tuple[dict[str, Any], ...] | None = None


class ProductPublishSkuSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: str
    sku: str
    title: str = ""
    title_source: str = ""
    stock: str = ""
    price: str = ""
    currency: str = ""
    video_names: tuple[str, ...] = Field(default=(), exclude_if=lambda names: not names)
    destinations: tuple[ProductPublishDestination, ...] = ()


class ProductPublishSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    draft_id: Annotated[TrimmedText, StringConstraints(max_length=160)]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)]
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    store_identity: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=255),
    ]
    store_label: Annotated[TrimmedText, StringConstraints(max_length=255)] = ""
    title: Annotated[TrimmedText, StringConstraints(max_length=500)] = ""
    category_id: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    listing_currency: Annotated[TrimmedText, StringConstraints(max_length=16)] = ""
    image_count: int = Field(default=0, ge=0)
    sku_items: tuple[ProductPublishSkuSummary, ...] = ()
    grouping_mode: str = ""
    destinations: tuple[ProductPublishDestination, ...] = ()


class ProductPublishValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    summary: ProductPublishSummary
    errors: list[PublishValidationIssue]
    warnings: list[PublishValidationIssue]
    validation_digest: Annotated[TrimmedText, StringConstraints(max_length=128)] = ""


class ProductPublishValidateBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    ok: bool
    passed: bool = False
    sku_count: int = Field(default=0, ge=0)
    validation: ProductPublishValidationResult | None = None
    error_code: Annotated[TrimmedText, StringConstraints(max_length=120)] = ""
    error: Annotated[TrimmedText, StringConstraints(max_length=1000)] = ""


class ProductPublishValidateBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int = Field(ge=0)
    passed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    items: list[ProductPublishValidateBatchItem] = Field(default_factory=list)


class PublishRequestConfirmation(BaseModel):
    """由 服务端 从已持久化确认状态构造，不能来自模型参数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    tool_call_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    validation_digest: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=128),
    ]
    confirmed_at: datetime


class ProductPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    idempotency_key: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=255),
    ]
    confirmation: PublishRequestConfirmation


class ProductPublishRequestResult(BaseModel):
    """发布队列已接收的提交回执；AI 发布操作以此结束，平台终态由后台确认。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    draft_id: Annotated[TrimmedText, StringConstraints(max_length=160)]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)]
    status: Annotated[TrimmedText, StringConstraints(max_length=80)] = Field(
        description="后台发布任务状态；提交回执不要求等待平台发布成功",
    )
    idempotent_replay: bool = False


class ProductPublishCapabilityRequest(BaseModel):
    """``product_publish_request`` Capability 的模型可见契约。

    审批摘要与 validation_digest 由服务端快照函数从发布校验结果生成；
    确认事实（task/step/confirmed_at）来自可信执行上下文。模型只提交
    发布目标（草稿 + 平台/站点），不提供任何审批 payload。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""


class ProductPublishBatchItemRequest(BaseModel):
    """批量发布请求中的单个显式目标。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""


class ProductPublishBatchCapabilityRequest(BaseModel):
    """``product_publish_request_batch`` Capability 的模型可见契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[ProductPublishBatchItemRequest] = Field(
        min_length=1,
        max_length=100,
        description="待批量提交发布的显式目标列表（每项含 draft_id 及可选 platform/site），同批不得重复同一目标。",
    )

    @model_validator(mode="after")
    def validate_distinct_targets(self) -> "ProductPublishBatchCapabilityRequest":
        seen: set[tuple[str, str, str]] = set()
        for item in self.items:
            key = (item.draft_id, item.platform.lower(), item.site.upper())
            if key in seen:
                raise ValueError(f"批量发布列表包含重复目标：{item.draft_id}")
            seen.add(key)
        return self


class ProductPublishBatchItemResult(BaseModel):
    """批量发布结果中的逐草稿入队回执。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    site: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    accepted: bool
    job_id: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    status: Annotated[TrimmedText, StringConstraints(max_length=80)] = ""
    idempotent_replay: bool = False
    error_code: Annotated[TrimmedText, StringConstraints(max_length=120)] = ""
    error: Annotated[TrimmedText, StringConstraints(max_length=1000)] = ""


class ProductPublishBatchResult(BaseModel):
    """批量发布提交回执：保留逐草稿 Job 与部分入队结果，不等待远端发布终态。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int = Field(ge=0)
    accepted_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    items: list[ProductPublishBatchItemResult] = Field(default_factory=list)
    summary: Annotated[TrimmedText, StringConstraints(max_length=1000)] = ""


__all__ = [
    "ProductPublishBatchCapabilityRequest",
    "ProductPublishBatchItemRequest",
    "ProductPublishBatchItemResult",
    "ProductPublishBatchResult",
    "ProductPublishCapabilityRequest",
    "ProductPublishDestination",
    "ProductPublishRequest",
    "ProductPublishRequestResult",
    "ProductPublishSummary",
    "ProductPublishValidateBatchItem",
    "ProductPublishValidateBatchRequest",
    "ProductPublishValidateBatchResult",
    "ProductPublishValidateRequest",
    "ProductPublishValidationResult",
    "PublishRequestConfirmation",
    "PublishIssueSku",
    "PublishRelatedIssue",
    "PublishValidationIssue",
]
