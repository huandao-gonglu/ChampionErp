from __future__ import annotations

"""图片池维护与图片翻译/编辑的 Capability 契约。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, TypeAdapter, model_validator

from .ai_tools import JobReferenceResult
from .image_sets import (
    CustomImageSetPageSpec,
    ImageSetCommonStrategy,
    ImageSetPlanMode,
    SkuVisualSpec,
)


TrimmedText = Annotated[str, StringConstraints(strip_whitespace=True)]


class ProductImageReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: TrimmedText = Field(min_length=1, max_length=160)
    asset_id: TrimmedText = Field(default="", max_length=200, description="留空按 mode 列出或网格快筛商品图片；传入素材 ID 高清读取指定原图。")
    task_id: TrimmedText = Field(default="", max_length=32, description="视频选材传原任务 ID。locate 核对图集候选，video_preview 查看源片。")
    mode: Literal["auto", "list", "read", "locate", "measure", "video_preview"] = Field(
        default="auto",
        description=(
            "默认 auto（传 asset_id 时高清读单图，留空时列出候选原图并将 SKU/组合子件原图排在最前）；"
            "多款尺寸重量用 measure 传 SKU 原图 asset_ids 去重精读，结果按图号返回 measurements。"
            "传 locate 时把多张原图拼成带编号与 asset_id 标题栏的联系表网格，一次扫描快速定位包含尺寸、规格表、重量或包装标注的图块，随后再对命中 asset_id 高清精读。"
        ),
    )
    draft_id: TrimmedText = Field(
        default="",
        max_length=160,
        description="可选草稿 ID；传入后优先置顶并标记该草稿已选 SKU 及组合 SKU 引用的全部子 SKU 对应原图（即使子 SKU 未勾选）。",
    )
    asset_ids: list[Annotated[TrimmedText, StringConstraints(min_length=1, max_length=200)]] = Field(
        default_factory=list,
        max_length=24,
        description="video_preview 传 1 至 4 个候选 ref。measure 必填 1 至 24 张本款绑定原图 ID。locate 可指定素材 ID 列表，留空时自动优先纳入全部 SKU/组合子件原图及详情/主图原图（最多 24 张）。",
    )
    source_only: bool = Field(default=True, description="提取商品事实只读取采集原图。明确查看加工效果时可设为 false。")
    question: TrimmedText = Field(default="转录可辨认的原文，并描述图片主体。", max_length=2000)

    @model_validator(mode="after")
    def _validate_mode(self):
        if self.mode == "video_preview":
            refs = [self.asset_id] if self.asset_id else self.asset_ids
            if (not self.draft_id or len(self.task_id) != 32 or (self.asset_id and self.asset_ids)
                    or not 1 <= len(refs) <= 4 or len(set(refs)) != len(refs)):
                raise ValueError("视频预览需要 draft_id、task_id 和 1 至 4 个候选引用")
            return self
        if self.task_id and (self.mode != "locate" or not self.draft_id or len(self.task_id) != 32):
            raise ValueError("视频图集选材需使用 locate 并传原 draft_id 和 task_id")
        if self.mode == "read" and not self.asset_id:
            raise ValueError("mode='read' 时必须提供 asset_id。")
        if self.mode == "locate" and self.asset_id:
            raise ValueError("mode='locate' 批量快筛时不要同时传单个 asset_id；请改用 asset_ids 或留空自动筛选。")
        if self.mode == "measure" and (not self.source_only or not self.asset_ids or self.asset_id):
            raise ValueError("measure 仅支持用 asset_ids 指定绑定的原图。")
        if self.asset_ids and self.mode not in ("locate", "measure"):
            raise ValueError("asset_ids 仅适用于 locate 或 measure。")
        return self


class ProductImageChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    asset_id: str
    usage: str
    is_main: bool
    sku: str
    sku_ids: list[str] = Field(default_factory=list, description="将该素材用作默认图片的全部商品 SKU ID。")
    sku_names: list[str] = Field(default_factory=list, description="关联商品 SKU 的规格名称（含组合子 SKU）。")
    bundle_sku_ids: list[str] = Field(default_factory=list, description="通过 bundle_components 引用到该子 SKU 原图的组合 SKU ID。")
    width: int | None = None
    height: int | None = None


class ImageMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    body: dict[str, float]
    note: str
    evidence_key: str = ""


class ProductImageReadResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: str
    images: list[ProductImageChoice]
    content: str = ""
    scanned_asset_ids: list[str] = Field(default_factory=list, description="本次实际送入视觉模型精读或网格快筛过的素材 ID。")
    measurements: dict[str, ImageMeasurement] = Field(default_factory=dict, description="按绑定原图 asset_id 索引，body 仅含明确本体标注（cm、kg），note 供核对款式、配置和标注含义。")
    failed_asset_ids: list[str] = Field(default_factory=list)
    evidence_key: str = Field(default="", description="可跨轮核验的单图凭据，由服务端按图片内容及商品规格生成。")


class ChatImagesSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: TrimmedText = Field(min_length=1, max_length=160)
    attachment_ids: list[Annotated[TrimmedText, StringConstraints(min_length=1, max_length=80)]] = Field(
        min_length=1, max_length=4, description="从模型所见的「对话图片 ID」按用户指定顺序选取。")



class ChatImagesSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    product_id: str
    asset_ids: list[str]


class MissingSkuFactItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group_key: str
    sku_ids: list[str]
    names: list[str]
    options_summary: str = ""
    candidate_reference_ids: list[str] = Field(default_factory=list)


class SkuSourceCheck(BaseModel):
    """按原图实际展示的内容核对单一子件组合。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_id: TrimmedText = Field(min_length=1, max_length=160, description="待补图的组合 SKU ID")
    asset_id: TrimmedText = Field(min_length=1, max_length=200, description="该组合当前子件原图 ID")
    reuse: bool = Field(strict=True, description="已读图且款式、型号、实发数量和配件均符合才允许复用")
    shown_quantity: int | None = Field(default=None, ge=1, strict=True, description="复用时必填，图中实际展示的子件销售单位数")


class DraftImagesPrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    decision: Literal["auto", "keep", "regenerate"] = Field(default="auto", description=(
        "完整准备默认 auto：未手动修改时按预设生成共用主图及 SKU 套图；已处理则返回待确认。"
        "用户明确保留现图时用 keep；明确要求生成套图或确认重做时用 regenerate。不得代替用户确认。"))
    expected_fingerprint: str = Field(default="", max_length=64, description="超量确认传本次 needs_confirmation 返回的 fingerprint，保持原范围与核图结果。keep/regenerate 传当前图片指纹。")
    mode: ImageSetPlanMode = Field(
        default="preset_direct",
        description="preset_direct 直接按内置系统提示词+风格预设+用户补充出图（默认、零规划等待）；custom_plan 使用主 AI 自行策划的 custom_pages 逐页出图。",
    )
    preset_id: str = Field(default="", max_length=64, description="套图风格预设 ID；留空自动采用该平台默认预设，可先通过 settings.image_presets 查询可用预设。")
    common_strategy: ImageSetCommonStrategy | None = Field(
        default=None,
        description="预设直出时的共用图策略；留空跟随所选风格预设默认策略（默认 preset_slots 按模板固定槽位直出）；可显式传 redraw_each 按参考原图 1 对 1 换风。",
    )
    count: int | None = Field(
        default=None,
        ge=1,
        le=8,
        description="共用图张数；留空自动采用所选预设配置的槽位数（preset_slots）或最多 6 张（redraw_each）。",
    )
    prompt: str = Field(default="", max_length=4000, description="用户补充或修改的视觉风格、构图与文案要求（优先覆写预设默认风格）。")
    style: str = Field(default="", max_length=2000, description="custom_plan 模式下可选的整体视觉风格说明；留空沿用所选预设风格。")
    custom_pages: list[CustomImageSetPageSpec] = Field(
        default_factory=list,
        max_length=8,
        description="仅 mode='custom_plan' 时传入，由主 AI 自己策划的逐页共用图方案（首张 role 必须为 main）。",
    )
    sku_visual_specs: list[SkuVisualSpec] = Field(
        default_factory=list,
        max_length=60,
        description="为缺少独立原图的 SKU 提供的外观事实描述与基准参考图 ID（主 AI 可结合商品资料或 product_image_read 读来源原图后填写）。",
    )
    skip_ambiguous_missing_skus: bool = Field(
        default=False,
        description="若缺图 SKU 外观模糊且用户明确表示先跳过这些规格时设为 true；默认 false 会在缺失视觉事实时返回待补全清单。",
    )
    scope: Literal["all", "common_only", "sku_only"] = Field(
        description="必选。仅补缺失 SKU 图用 sku_only，保留共用图和已绑定图。整套重绘用 all，仅共用图用 common_only。prompt 不能改变范围。",
    )
    sku_source_checks: list[SkuSourceCheck] = Field(
        default_factory=list, exclude_if=lambda checks: not checks,
        description="仅 sku_only。对提示核图的同款组合，逐款提供原图核对结果。符合直接复用，不符合再合成。",
    )
    confirm_large_batch: bool = Field(
        default=False,
        description="单草稿预计生成超过动态自动上限（基础 20 张 + 组合 SKU 图张数，兜底上限 60 张）时，须经用户确认后设为 true 并传入 expected_fingerprint 才提交该范围。",
    )

    @model_validator(mode="after")
    def check_scope(self):
        if self.scope == "sku_only":
            if self.mode != "preset_direct" or self.custom_pages or self.count or self.common_strategy:
                raise ValueError("sku_only 仅补缺图，不能指定共用页、张数或共用图策略。")
            if self.decision == "keep":
                raise ValueError("sku_only 自动保留已有图片，补缺图请使用 auto。")
            if len({check.sku_id for check in self.sku_source_checks}) != len(self.sku_source_checks):
                raise ValueError("同一组合 SKU 不能重复提交原图核对结果。")
        elif self.sku_source_checks:
            raise ValueError("仅 sku_only 可以指定 sku_source_checks。")
        return self


class DraftImagesPrepareResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: str
    status: Literal["queued", "needs_confirmation", "needs_sku_visual_facts", "kept", "generated", "failed", "needs_selection"]
    fingerprint: str
    message: str
    batch_id: str = ""
    planned_count: int = 0
    generated_count: int = 0
    failed_count: int = 0
    synthesized_sku_count: int = 0
    reused_sku_count: int = 0
    missing_skus: list[MissingSkuFactItem] = Field(default_factory=list)


class DraftImageSetApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]
    batch_id: TrimmedText = Field(
        default="",
        max_length=200,
        description="已生成套图批次 ID；留空默认使用该草稿最近一次生成的套图批次。",
    )
    page_keys: list[Annotated[TrimmedText, StringConstraints(min_length=1, max_length=160)]] = Field(
        default_factory=list,
        max_length=100,
        description="可选，指定要采用的套图页面 key（共用图按传入顺序排列）；留空默认采用目标范围内的全部已成功页面。",
    )
    scope: Literal["all", "common_only", "sku_only"] = Field(
        default="all",
        description="应用范围：all 同时应用共用主图与 SKU 图；common_only 仅应用共用主图；sku_only 仅应用 SKU 图。",
    )
    allow_partial: bool = Field(
        default=False,
        description="当套图批次存在失败/结果未知页面或部分 SKU 已取消勾选时，是否允许仅应用已成功且仍勾选的页面；默认 false 会拒绝并列出详情。",
    )


class DraftImageSetApplyResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: str
    product_id: str
    batch_id: str
    source: Literal["manual", "ai"]
    changed: bool
    updated_at: str
    applied_common_count: int = 0
    applied_sku_count: int = 0
    applied_sku_ids: list[str] = Field(default_factory=list)
    applied_page_keys: list[str] = Field(default_factory=list)
    skipped_page_keys: list[str] = Field(default_factory=list)
    skipped_sku_ids: list[str] = Field(default_factory=list)
    image_preparation_status: str = ""
    fingerprint: str = ""
    message: str = ""


_WAIT_BATCH_LIMIT = 50
_WAIT_GROUP_PREFIX = "draft_image_wait_group_v2_"
_WaitBatchId = Annotated[TrimmedText, StringConstraints(min_length=1, max_length=200)]
_WAIT_GROUP_IDS = TypeAdapter(Annotated[list[_WaitBatchId], Field(min_length=2, max_length=_WAIT_BATCH_LIMIT)])


class DraftImageBatchRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: TrimmedText = Field(min_length=1, max_length=160)
    batch_id: _WaitBatchId


class DraftImagesWaitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    draft_id: TrimmedText = Field(default="", max_length=160, description="单草稿等待时传入草稿 ID；多草稿请改传 batches。")
    batch_id: TrimmedText = Field(default="", max_length=200, description="单草稿等待时传入提交套图返回的批次编号；多草稿请改传 batches。")
    batches: list[DraftImageBatchRef] = Field(
        default_factory=list,
        max_length=_WAIT_BATCH_LIMIT,
        description="多草稿批量等待时一次传入全部 (draft_id, batch_id)，无需拆分多次调用。",
    )

    @model_validator(mode="after")
    def _validate_target(self) -> "DraftImagesWaitRequest":
        has_single = bool(self.draft_id or self.batch_id)
        has_batch = bool(self.batches)
        if has_single and has_batch:
            raise ValueError("单草稿等待与批量 batches 不能同时传入。")
        if has_batch:
            return self
        if not self.draft_id or not self.batch_id:
            raise ValueError("请提供 draft_id 与 batch_id，或传入 batches 列表。")
        return self


class DraftImagesWaitResult(JobReferenceResult):
    """多批次引用随原生工具回执保存，不为只读等待另建持久任务。"""

    # 仅放宽套图等待引用，容纳 50 个最长 200 字符的批次号及 JSON 转义。
    job_id: str = Field(min_length=1, max_length=64 * 1024)

    @staticmethod
    def group_id(batch_ids: list[str]) -> str:
        return _WAIT_GROUP_PREFIX + _WAIT_GROUP_IDS.dump_json(batch_ids).decode()

    @staticmethod
    def group_members(job_id: str) -> list[str] | None:
        if not job_id.startswith(_WAIT_GROUP_PREFIX):
            return None
        members = _WAIT_GROUP_IDS.validate_json(job_id[len(_WAIT_GROUP_PREFIX):])
        if len(set(members)) != len(members):
            raise ValueError("套图等待组包含重复批次。")
        return members


class ImagePoolUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    uploads: Annotated[tuple[dict[str, JsonValue], ...], Field(min_length=1)]


class ImagePoolUploadResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: TrimmedText
    uploaded_count: int = Field(default=0, ge=0)
    image_pool: tuple[dict[str, JsonValue], ...] = ()


class ImagePoolSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    image_pool: tuple[dict[str, JsonValue], ...] = ()


class ImagePoolSaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: TrimmedText
    image_pool: tuple[dict[str, JsonValue], ...] = ()


class ImagePoolActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    action: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=40)]
    params: dict[str, JsonValue] = Field(default_factory=dict)


class ImagePoolActionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: TrimmedText
    action: TrimmedText
    persisted: bool = False
    image_pool: tuple[dict[str, JsonValue], ...] = ()


class ImagePoolSyncGeneratedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]


class ImagePoolSyncGeneratedResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: TrimmedText
    image_pool: tuple[dict[str, JsonValue], ...] = ()


class ImageTranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = (
        ""
    )
    target_language: Annotated[TrimmedText, StringConstraints(max_length=80)] = Field(default="", description="目标语言；指定草稿时可沿用其刊登语言。")
    source_image_ids: tuple[str, ...] = Field(min_length=1, description="实际要翻译的原图 ID，逐张指定。")
    mode: Annotated[TrimmedText, StringConstraints(max_length=40)] = "translate"
    apply_to_draft: bool = False
    draft_id: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    draft_image_strategy: Annotated[TrimmedText, StringConstraints(max_length=40)] = (
        ""
    )


class ImageEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: Annotated[
        TrimmedText,
        StringConstraints(min_length=1, max_length=160),
    ]
    prompt: Annotated[TrimmedText, StringConstraints(min_length=1, max_length=4000)]
    platform: Annotated[TrimmedText, StringConstraints(max_length=80)] = (
        ""
    )
    source_image_ids: tuple[str, ...] = Field(
        default=(),
        description="显式源图片 ID；省略时由服务端选择商品主图。",
    )
    set_as_main: bool = Field(
        default=False,
        description="编辑成功后是否把第一张生成图设为商品主图。",
    )
    apply_to_draft: bool = False
    draft_id: Annotated[TrimmedText, StringConstraints(max_length=160)] = ""
    draft_image_strategy: Annotated[TrimmedText, StringConstraints(max_length=40)] = (
        ""
    )


class ImageGenerationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    product_id: TrimmedText
    generated_count: int = Field(default=0, ge=0)
    image_pool_items: tuple[dict[str, JsonValue], ...] = ()
    draft_id: TrimmedText = ""
    main_image_id: TrimmedText = ""
    message: TrimmedText = ""
    status: Literal["completed", "partial", "failed"] = "completed"
    batch_id: str = ""
    total: int = 0
    success_count: int = 0
    failed_count: int = 0
    items: tuple[dict[str, JsonValue], ...] = ()


__all__ = [
    "ProductImageChoice",
    "ProductImageReadRequest",
    "ProductImageReadResult",
    "ChatImagesSaveRequest",
    "ChatImagesSaveResult",
    "DraftImageSetApplyRequest",
    "DraftImageSetApplyResult",
    "DraftImagesPrepareRequest",
    "SkuSourceCheck",
    "DraftImagesPrepareResult",
    "DraftImagesWaitRequest",
    "ImageEditRequest",
    "ImageGenerationResult",
    "ImagePoolActionRequest",
    "ImagePoolActionResult",
    "ImagePoolSaveRequest",
    "ImagePoolSaveResult",
    "ImagePoolSyncGeneratedRequest",
    "ImagePoolSyncGeneratedResult",
    "ImagePoolUploadRequest",
    "ImagePoolUploadResult",
    "ImageTranslateRequest",
]
