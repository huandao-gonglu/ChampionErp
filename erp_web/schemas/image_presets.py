"""电商套图视觉风格预设与槽位模板契约。"""

from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .image_sets import ImageSetCommonStrategy, ImageSetRole

ImageAspectRatio = Literal["auto", "1:1", "3:4", "4:3"]
ImagePresetPlatform = Literal["mercadolibre", "yandex", "ozon"]
ALLOWED_PRESET_PLATFORMS: tuple[ImagePresetPlatform, ...] = ("mercadolibre", "yandex", "ozon")


class ImagePresetSlotPayload(TypedDict):
    key: str
    title: str
    role: ImageSetRole
    prompt: str


class ImageStylePresetPayload(TypedDict):
    id: str
    name: str
    description: str
    builtin: bool
    platforms: list[str]
    aspect_ratio: ImageAspectRatio
    default_common_strategy: NotRequired[ImageSetCommonStrategy]
    allow_main_image_text: NotRequired[bool]
    style_prompt: str
    main_page_prompt: str
    secondary_page_prompt: str
    sku_page_prompt: str
    missing_sku_page_prompt: str
    slots: list[ImagePresetSlotPayload]


class ImagePresetsConfigurationPayload(TypedDict):
    default_preset_by_platform: dict[str, str]
    custom_presets: list[ImageStylePresetPayload]


class ImagePresetsViewPayload(TypedDict):
    default_preset_by_platform: dict[str, str]
    presets: list[ImageStylePresetPayload]
    builtin_presets: NotRequired[list[ImageStylePresetPayload]]
    builtin_system_prompt: NotRequired[str]


class ImagePresetSlot(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    key: str = Field(min_length=1, max_length=60, pattern=r"^[a-zA-Z0-9_-]+$")
    title: str = Field(min_length=1, max_length=100)
    role: ImageSetRole
    prompt: str = Field(min_length=1, max_length=2000)


class ImageStylePreset(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    builtin: bool = False
    platforms: list[ImagePresetPlatform] = Field(default_factory=lambda: list(ALLOWED_PRESET_PLATFORMS))
    aspect_ratio: ImageAspectRatio = "auto"
    default_common_strategy: ImageSetCommonStrategy = "preset_slots"
    allow_main_image_text: bool = False
    style_prompt: str = Field(min_length=1, max_length=2000)
    main_page_prompt: str = Field(min_length=1, max_length=2000)
    secondary_page_prompt: str = Field(min_length=1, max_length=2000)
    sku_page_prompt: str = Field(min_length=1, max_length=2000)
    missing_sku_page_prompt: str = Field(min_length=1, max_length=2000)
    slots: list[ImagePresetSlot] = Field(min_length=2, max_length=8)

    @model_validator(mode="after")
    def validate_slots_and_platforms(self) -> "ImageStylePreset":
        if not self.platforms:
            self.platforms = list(ALLOWED_PRESET_PLATFORMS)
        else:
            self.platforms = list(dict.fromkeys(self.platforms))
        keys = [slot.key for slot in self.slots]
        if len(set(keys)) != len(keys):
            raise ValueError("预设槽位标识不能重复。")
        if self.slots[0].role != "main" or any(slot.role == "main" for slot in self.slots[1:]):
            raise ValueError("预设槽位必须且只能以一张主图（main）开始。")
        return self


class ImagePresetsConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    default_preset_by_platform: dict[str, str] = Field(default_factory=dict)
    custom_presets: list[ImageStylePreset] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def validate_unique_presets(self) -> "ImagePresetsConfiguration":
        ids = [preset.id for preset in self.custom_presets]
        if len(set(ids)) != len(ids):
            raise ValueError("自定义风格预设标识不能重复。")
        cleaned: dict[str, str] = {}
        for platform, preset_id in self.default_preset_by_platform.items():
            key = str(platform or "").strip().lower()
            value = str(preset_id or "").strip()
            if key in ALLOWED_PRESET_PLATFORMS and value:
                cleaned[key] = value
        self.default_preset_by_platform = cleaned
        return self


__all__ = [
    "ALLOWED_PRESET_PLATFORMS",
    "ImageAspectRatio",
    "ImagePresetPlatform",
    "ImagePresetSlot",
    "ImagePresetSlotPayload",
    "ImagePresetsConfiguration",
    "ImagePresetsConfigurationPayload",
    "ImagePresetsViewPayload",
    "ImageStylePreset",
    "ImageStylePresetPayload",
]
