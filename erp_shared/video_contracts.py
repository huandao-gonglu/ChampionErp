"""视频制作的持久化和跨端契约。只允许业务引用，媒体文件另行传输。"""
from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ENGINE_VERSION = "desktop-video-1"
OCR_VERSION = "pp-ocrv6-tiny-video-1"
CHUNK_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 100_000_000
MAX_BGM_BYTES = 20 * 1024 * 1024
MIN_COMPOSE_IMAGES = 1
MAX_COMPOSE_IMAGES = 12
SLIDE_JITTER_LIMIT_PX = 1.0
MAX_SUBTITLES = 60

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
TaskId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Reference = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[\w-][\w.:@-]*$")]
Preset = Literal["auto", "clean", "translate", "music_only", "original", "slideshow"]
AudioMode = Literal["keep", "mute", "replace_bgm", "mix_bgm"]
EraseMode = Literal["inpaint", "blur", "mosaic", "solid", "delogo", "none"]
VideoStatus = Literal[
    "registering", "waiting_images", "waiting_desktop", "awaiting_selection", "preparing", "recognizing",
    "translating", "rendering", "finalizing", "paused", "completed", "review", "no_subtitles",
    "skipped", "failed", "cancelled", "unknown", "waiting_result",
]
FINAL_STATES = frozenset({"completed", "review", "no_subtitles", "skipped", "failed", "cancelled", "unknown"})
ATTENTION_STATES = FINAL_STATES | {"awaiting_selection", "paused"}


def fingerprint(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


class VideoModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SlideCrop(VideoModel):
    """保留区域以摆正后的单张原图为基准，调序不改变裁剪对象。"""
    image_id: Reference
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if self.x + self.w > 1 or self.y + self.h > 1:
            raise ValueError("图集裁剪区域超出原图")
        return self


def check_slide_crops(ids: list[str], crops: list[SlideCrop]) -> None:
    keys = {crop.image_id for crop in crops}
    if len(keys) != len(crops) or not keys.issubset(ids):
        raise ValueError("仅能裁剪已选图片，同一张图只能指定一次裁剪")


class DraftVideoItem(VideoModel):
    draft_id: Reference
    preset: Preset = "auto"
    source_ref: Annotated[str, Field(pattern=r"^(?:[a-f0-9]{64}|src_[a-f0-9]{32})$")] | None = None
    image_ids: list[Reference] | None = Field(
        default=None, min_length=MIN_COMPOSE_IMAGES, max_length=MAX_COMPOSE_IMAGES,
        description="按播放顺序填写。仅用户明确指定图片时首次传入。自主选图先省略此项，待选时从原 task_id 的识图结果选取。")
    image_crops: list[SlideCrop] | None = Field(
        default=None, max_length=MAX_COMPOSE_IMAGES,
        description="仅填需局部取景的已选图。image_id 对应 image_ids，x、y 为左上角，w、h 为保留宽高，均用单图 0～1 比例。")
    image_batch_id: Reference | None = None
    bgm_id: Annotated[str, Field(pattern=r"^(?:builtin:[a-z0-9_-]{1,64}|(?:shared|user):[a-f0-9]{64})$")] | None = None
    audio_mode: AudioMode | None = None
    target_language: Annotated[str, Field(min_length=2, max_length=40, pattern=r"^[\w -]+$")] | None = None
    erase_mode: EraseMode | None = None
    aspect_ratio: Literal["1:1", "9:16", "16:9"] | None = None
    seconds_per_image: float | None = Field(default=None, ge=1.5, le=8)
    motion: Literal["ken_burns", "zoom_in", "static"] | None = None
    transition: Literal["fade", "slideleft", "wipeleft", "none"] | None = None
    fit_mode: Literal["blur_fill", "white_pad", "cover"] | None = None
    adopt: bool = True
    remake: bool = False
    task_id: TaskId | None = None

    @model_validator(mode="after")
    def check_combination(self) -> Self:
        slides = self.preset == "slideshow" or self.image_ids is not None
        if self.image_ids and len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError("指定图片有重复，请按顺序选择不同图片")
        if self.image_crops:
            check_slide_crops(self.image_ids or [], self.image_crops)
        if self.image_ids and self.image_batch_id:
            raise ValueError("指定图片和等待套图不能同时使用")
        if (self.source_ref and (slides or self.image_batch_id)) or (
            (slides or self.image_batch_id) and self.preset not in ("slideshow", "auto")
        ):
            raise ValueError("源片与图集参数冲突")
        if self.preset not in ("slideshow", "auto") and any(
            (self.aspect_ratio, self.seconds_per_image, self.motion, self.transition, self.fit_mode)
        ):
            raise ValueError("仅图集可以指定画幅、时长、运镜、转场和适配")
        if self.target_language and self.preset != "translate":
            raise ValueError("仅翻译模式可以指定目标语言")
        if self.erase_mode and (slides or self.preset not in ("auto", "clean", "translate")):
            raise ValueError("仅去字幕或翻译时可以指定擦除方式")
        if self.erase_mode == "none" and self.preset != "translate":
            raise ValueError("仅翻译叠加模式可保留原字")
        if self.preset == "original" and (self.bgm_id or self.audio_mode not in (None, "keep")):
            raise ValueError("保留原片不能变更音轨")
        if self.bgm_id and self.audio_mode in ("keep", "mute"):
            raise ValueError("原声或静音不能同时指定配乐")
        if slides and self.audio_mode in ("keep", "mix_bgm"):
            raise ValueError("图集无原声，请选择配乐或静音")
        if self.preset == "music_only" and self.audio_mode == "keep":
            raise ValueError("仅换配乐时请指定音乐或静音")
        return self

    def effective_audio(self) -> AudioMode:
        if self.audio_mode:
            return self.audio_mode
        if self.preset in ("original", "translate") and not self.bgm_id:
            return "keep"
        return "replace_bgm"


class WaitVideo(VideoModel):
    draft_id: Reference
    task_id: TaskId


class VideoReceipt(VideoModel):
    draft_id: str = ""
    task_id: str = ""
    status: VideoStatus
    preset: str = ""
    source_ref: str = ""
    reason: str = ""
    selection_reason: str = ""
    bgm_id: str = ""
    recognized_count: int = 0
    processed_count: int = 0
    image_count: int = 0
    image_batch_id: str = ""
    target_language: str = ""
    step: str = ""
    video_id: str = ""
    project_id: str = ""
    adopted_sku_ids: list[str] = Field(default_factory=list)
    adoption: str = "none"
    review_points: list[dict] = Field(default_factory=list)
    candidates: list[dict] = Field(default_factory=list)
    reused: bool = False
    ocr_cached: bool = False
    translation_cached: bool = False
    progress: int = Field(default=0, ge=0, le=100)


class ProjectImage(VideoModel):
    id: str
    sha256: Digest


class VideoCorrection(VideoModel):
    source_text: str = Field(max_length=500)
    translated_to: str = Field(default="", max_length=40)
    subtitle_index: int | None = Field(default=None, ge=0, lt=MAX_SUBTITLES)
    mask_index: int | None = Field(default=None, ge=0, lt=MAX_SUBTITLES)


class VideoProject(VideoModel):
    version: Literal[1] = 1
    engine_version: str = ENGINE_VERSION
    product_id: str
    preset: str
    source_id: str = ""
    images: list[ProjectImage] = Field(default_factory=list, max_length=MAX_COMPOSE_IMAGES)
    options: dict[str, Any]
    bgm_digest: str = ""
    timeline: dict[str, Any] = Field(default_factory=dict)
    ocr: dict[str, Any] = Field(default_factory=dict)
    corrections: list[dict] = Field(default_factory=list)
    translations: list[str] = Field(default_factory=list)
    quality: dict[str, Any] = Field(default_factory=dict)
    output_id: str = ""
    parent_id: str = ""
    target_language: str = ""
    roi: dict[str, float] | None = None


class MediaFile(VideoModel):
    name: str = Field(pattern=r"^(?:input|bgm|image_[0-9]{1,2}|source_[0-9]{1,2}|movie|poster|audio|preview_[0-9]{1,2})$")
    sha256: Digest
    size: int = Field(gt=0, le=MAX_VIDEO_BYTES)


class DesktopVideoParams(VideoModel):
    scope: Digest
    task_id: TaskId
    ticket: TaskId
    inputs: list[MediaFile] = Field(default_factory=list, max_length=21)
    filename: str = Field(default="商品视频.mp4", max_length=240)
    source_url: str = Field(default="", max_length=2048)
    bgm_name: str = Field(default="", max_length=100)
    options: dict[str, Any] = Field(default_factory=dict)
    source_urls: list[str] = Field(default_factory=list, max_length=20)


class ReturnedAsset(VideoModel):
    id: Digest
    filename: str = Field(min_length=1, max_length=240)
    size_bytes: int = Field(gt=0, le=MAX_VIDEO_BYTES)
    duration: float = Field(gt=0, le=1200)
    width: int = Field(gt=0, le=1920)
    height: int = Field(gt=0, le=1920)
    fps: float = Field(ge=20, le=30)
    codec: Literal["h264"]


class OcrSegment(VideoModel):
    sourceText: str = Field(min_length=1, max_length=500)
    startSec: float = Field(ge=0, le=1200)
    endSec: float = Field(gt=0, le=1200)
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_region(self) -> Self:
        if (self.endSec <= self.startSec or self.x + self.w > 1.001 or self.y + self.h > 1.001
                or not self.sourceText.strip()):
            raise ValueError("字幕时段、原文或画面区域无效")
        return self


class ScanRegion(VideoModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if self.x + self.w > 1.001 or self.y + self.h > 1.001:
            raise ValueError("识别区域超出画面")
        return self


class PreviewInfo(VideoModel):
    sha256: Digest
    duration: float = Field(gt=0, le=1200)
    times: list[float] = Field(min_length=6, max_length=9)


class ReviewPoint(VideoModel):
    reason: str = Field(min_length=1, max_length=300)
    time: float = Field(ge=0, le=1200)


class RenderIssue(ReviewPoint):
    position: int | None = Field(default=None, ge=1, le=MAX_COMPOSE_IMAGES)


class FrameCheck(VideoModel):
    position: int = Field(ge=1, le=MAX_SUBTITLES)
    time: float = Field(ge=0, le=1200)
    difference: float = Field(ge=0, le=255)


class ResidualCheck(VideoModel):
    checks: list[float] = Field(max_length=MAX_SUBTITLES)
    issues: list[RenderIssue] = Field(max_length=1024)


class ReturnedQuality(VideoModel):
    engine_version: str
    decoded: bool
    passed: bool
    has_audio: bool
    frames: int = Field(gt=0, le=36_002)
    review_points: list[RenderIssue] = Field(max_length=1024)
    reason: str = Field(default="", max_length=300)
    expected_frames: int = Field(default=0, ge=0, le=36_002)
    slides: list[FrameCheck] = Field(default_factory=list, max_length=MAX_COMPOSE_IMAGES + 2)
    transitions: list[float] = Field(default_factory=list, max_length=MAX_COMPOSE_IMAGES - 1)
    overlap_frames: int = Field(default=0, ge=0, le=25)
    fit_mode: str = ""
    image_crops: list[SlideCrop] = Field(default_factory=list, max_length=MAX_COMPOSE_IMAGES)
    # 每张动态图的帧间位移变化量，单位为成片像素。纹理不足时用空值表示无法估计。
    motion_jitter: list[Annotated[float, Field(ge=0)] | None] = Field(default_factory=list, max_length=MAX_COMPOSE_IMAGES)
    timeline_checks: list[float] = Field(default_factory=list, max_length=MAX_SUBTITLES * 2)
    flicker_checks: int = Field(default=0, ge=0)
    subtitle_count: int = Field(default=0, ge=0, le=MAX_SUBTITLES)
    text_checks: list[FrameCheck] = Field(default_factory=list, max_length=MAX_SUBTITLES)
    residual: ResidualCheck | None = None

    @model_validator(mode="after")
    def consistency(self) -> Self:
        if self.engine_version != ENGINE_VERSION or not self.decoded:
            raise ValueError("桌面引擎版本或解码回执无效")
        if self.passed == bool(self.review_points) or (self.passed and (self.reason or (self.residual and self.residual.issues))):
            raise ValueError("质检结论与问题清单不一致")
        return self


class OcrTrack(VideoModel):
    version: str
    status: Literal["no_subtitles", "overflow", "ready", "review"]
    segments: list[OcrSegment] = Field(max_length=MAX_SUBTITLES)
    count: int = Field(ge=0)
    samples: int = Field(gt=0)
    trusted: list[int] = Field(max_length=MAX_SUBTITLES)
    excluded: list[int] = Field(max_length=MAX_SUBTITLES)
    issues: list[ReviewPoint] = Field(max_length=1024)

    @model_validator(mode="after")
    def complete(self) -> Self:
        if self.version != OCR_VERSION:
            raise ValueError("桌面字幕识别版本不一致，请更新客户端")
        if self.status == "overflow":
            if self.count <= MAX_SUBTITLES or not self.issues:
                raise ValueError("缺少字幕超限信息")
            return self
        if len(self.segments) != self.count or (self.status == "no_subtitles") != (self.count == 0):
            raise ValueError("字幕数量与扫描结果不一致")
        groups = self.trusted + self.excluded
        if len(set(groups)) != len(groups) or any(i < 0 or i >= self.count for i in groups):
            raise ValueError("字幕分类索引错误")
        if self.status == "ready" and (self.issues or len(groups) != self.count or not self.trusted):
            raise ValueError("存在尚未确认的字幕段")
        if self.status == "review" and not self.issues:
            raise ValueError("缺少字幕待查依据")
        return self
