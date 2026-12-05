"""套图的可编辑设计方案与缺图 SKU 补画契约；图片执行进度仍归既有图片批次。"""

from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_IMAGE_SET_REFERENCES = 12
MAX_SYNTHESIZED_SKU_REFERENCES = 6

ImageSetRole = Literal["main", "detail", "scene", "selling_point", "material", "size", "package"]
ImageSetCommonStrategy = Literal["redraw_each", "preset_slots"]
ImageSetSkuSourceMode = Literal["original", "synthesized"]
ImageSetPlanMode = Literal["preset_direct", "custom_plan"]
ImageSetAspectRatio = Literal["auto", "1:1", "3:4", "4:3"]


class ImageSetPagePayload(TypedDict):
    key: str
    title: str
    role: ImageSetRole
    prompt: str
    source_image_ids: list[str]
    scope: NotRequired[Literal["common", "sku"]]
    sku_ids: NotRequired[list[str]]
    sku_source_mode: NotRequired[ImageSetSkuSourceMode]
    visual_description: NotRequired[str]


class ImageSetPlanPayload(TypedDict):
    style: str
    pages: list[ImageSetPagePayload]
    mode: NotRequired[ImageSetPlanMode]
    common_strategy: NotRequired[ImageSetCommonStrategy | None]
    preset_id: NotRequired[str]
    user_prompt: NotRequired[str]
    aspect_ratio: NotRequired[ImageSetAspectRatio]
    allow_main_image_text: NotRequired[bool]


class SkuVisualSpecPayload(TypedDict):
    sku_ids: list[str]
    reference_image_ids: list[str]
    visual_description: str


class MissingSkuGroupPayload(TypedDict):
    group_key: str
    sku_ids: list[str]
    names: list[str]
    options_summary: str
    has_visual_facts: bool
    auto_description: str
    candidate_reference_ids: list[str]
    is_bundle: NotRequired[bool]


class DraftSkuImageInspectionPayload(TypedDict):
    bound_sku_count: int
    missing_with_facts: list[MissingSkuGroupPayload]
    missing_needs_visual_fact: list[MissingSkuGroupPayload]
    candidate_reference_ids: list[str]


class SkuVisualSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku_ids: list[str] = Field(min_length=1, max_length=50, description="共用同一视觉外观描述的缺图 SKU ID 列表")
    reference_image_ids: list[str] = Field(
        min_length=1,
        max_length=MAX_SYNTHESIZED_SKU_REFERENCES,
        description=f"同商品用于保持主体结构一致的基准参考图 ID（1 至 {MAX_SYNTHESIZED_SKU_REFERENCES} 张）",
    )
    visual_description: str = Field(
        min_length=2,
        max_length=2000,
        description="基于商品事实或来源原图总结的该 SKU 真实外观描述（颜色、数量、材质、配件等）",
    )

    @model_validator(mode="after")
    def unique_ids(self) -> "SkuVisualSpec":
        if len(set(self.sku_ids)) != len(self.sku_ids):
            raise ValueError("同一外观描述中的 SKU ID 不能重复。")
        if len(set(self.reference_image_ids)) != len(self.reference_image_ids):
            raise ValueError("基准参考图 ID 不能重复。")
        return self


class CustomImageSetPageSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    key: str = Field(default="", max_length=60)
    title: str = Field(min_length=1, max_length=100, description="中文页面名称")
    role: ImageSetRole
    prompt: str = Field(min_length=1, max_length=4000, description="本页构图、视觉要点与用「」标出的目标语言上图文案")
    source_image_ids: list[str] = Field(min_length=1, max_length=MAX_IMAGE_SET_REFERENCES)


class ImageSetPage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    key: str = Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9_-]+$")
    title: str = Field(min_length=1, max_length=100, description="供运营审核的中文图片名称，品牌和型号可保留原文")
    role: ImageSetRole
    prompt: str = Field(min_length=1, max_length=4000, description="用中文说明构图、事实依据和视觉要求，用引号标出按草稿目标语言书写的上图文字")
    source_image_ids: list[str] = Field(min_length=1, max_length=MAX_IMAGE_SET_REFERENCES, description="支持该画面的参考素材 ID")
    scope: Literal["common", "sku"] = "common"
    sku_ids: list[str] = Field(default_factory=list, description="SKU 图对应的规格 ID；共用图为空")
    sku_source_mode: ImageSetSkuSourceMode = Field(default="original", description="original 使用 SKU 独立原图；synthesized 基于基准图与规格事实合成")
    visual_description: str = Field(default="", max_length=2000, description="缺图 SKU 合成时严格遵循的真实外观描述")


class ImageSetPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    style: str = Field(min_length=1, max_length=2000, description="用中文说明整套图片的配色、字体、布局和视觉风格")
    pages: list[ImageSetPage] = Field(min_length=1)
    mode: ImageSetPlanMode = "preset_direct"
    common_strategy: ImageSetCommonStrategy | None = None
    preset_id: str = Field(default="", max_length=64)
    user_prompt: str = Field(default="", max_length=4000)
    aspect_ratio: ImageSetAspectRatio = "auto"
    allow_main_image_text: bool = False

    @model_validator(mode="after")
    def coherent_pages(self) -> "ImageSetPlan":
        if len({page.key for page in self.pages}) != len(self.pages):
            raise ValueError("套图的页面标识不能重复。")
        common = [page for page in self.pages if page.scope == "common"]
        if common and not 1 <= len(common) <= 8:
            raise ValueError("共用套图需要 1 至 8 张图片。")
        if common and (common[0].role != "main" or any(page.role == "main" for page in common[1:])):
            raise ValueError("套图必须且只能以一张主图开始。")
        sku_ids: list[str] = []
        for page in self.pages:
            if page.scope == "common" and page.sku_ids:
                raise ValueError("共用图不能绑定独立 SKU。")
            if page.scope == "sku":
                if not page.sku_ids or page.role != "main":
                    raise ValueError("SKU 图必须绑定规格，且角色为主图。")
                if page.sku_source_mode == "synthesized":
                    if not (1 <= len(page.source_image_ids) <= MAX_SYNTHESIZED_SKU_REFERENCES):
                        raise ValueError(f"缺图/组合 SKU 合成需要 1 至 {MAX_SYNTHESIZED_SKU_REFERENCES} 张同商品基准参考图。")
                    if not page.visual_description.strip():
                        raise ValueError("缺图 SKU 合成必须提供明确的外观与规格事实描述。")
                elif len(page.source_image_ids) != 1:
                    raise ValueError("SKU 图必须绑定规格，并以该规格的一张原图作为参考。")
                sku_ids.extend(page.sku_ids)
        if len(set(sku_ids)) != len(sku_ids):
            raise ValueError("每个 SKU 只能对应一张规格图。")
        return self


__all__ = [
    "CustomImageSetPageSpec",
    "DraftSkuImageInspectionPayload",
    "ImageSetAspectRatio",
    "ImageSetCommonStrategy",
    "ImageSetPage",
    "ImageSetPagePayload",
    "ImageSetPlan",
    "ImageSetPlanMode",
    "ImageSetPlanPayload",
    "ImageSetRole",
    "ImageSetSkuSourceMode",
    "MAX_IMAGE_SET_REFERENCES",
    "MAX_SYNTHESIZED_SKU_REFERENCES",
    "MissingSkuGroupPayload",
    "SkuVisualSpec",
    "SkuVisualSpecPayload",
]
