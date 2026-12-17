"""本机 OCR 只回传文字、置信度及位置。SKU 归属与候选数值由后端核对。"""
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from erp_web.schemas.business_data import ProductDataParameters
from erp_web.schemas.product_facts import Identity

OCR_VERSION = "pp-ocrv6-tiny-768-v1"
ImageDigest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class OcrLine(TypedDict):
    text: str
    score: float
    poly: list[list[int]]


class SkuOcrRow(TypedDict):
    sku_id: str
    asset_id: str
    sha256: str
    status: Literal["unavailable", "pending", "ready", "empty"]
    image_url: str
    match_text: str
    lines: list[OcrLine]
    candidates: dict[str, float]


class SkuOcrResult(TypedDict):
    product_id: str
    updated_at: str
    version: str
    rows: list[SkuOcrRow]


class OcrInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Coordinate = Annotated[int, Field(ge=0, le=8192)]
Point = Annotated[list[Coordinate], Field(min_length=2, max_length=2)]


class LineInput(OcrInput):
    text: str = Field(min_length=1, max_length=1024)
    score: float = Field(ge=0, le=1)
    poly: list[Point] = Field(min_length=4, max_length=4)


class PrepareOcrOriginals(OcrInput):
    product_id: Identity
    sku_ids: list[Identity] = Field(min_length=1, max_length=24)


class ImageReceipt(OcrInput):
    sku_id: Identity
    asset_id: Identity
    sha256: ImageDigest
    lines: list[LineInput] = Field(max_length=256)


class OcrReceipts(OcrInput):
    product_id: Identity
    version: Literal["pp-ocrv6-tiny-768-v1"]
    items: list[ImageReceipt] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def unique_images(self):
        if len({item.sha256 for item in self.items}) != len(self.items):
            raise ValueError("重复的图片回执。")
        return self


class SkuOcrQuery(ProductDataParameters):
    include_urls: bool = False

    def for_catalog_read(self):
        # 只有原图传输需要 /file 地址，业务分析通过 asset_id 和摘要定位。
        return self.model_copy(update={"include_urls": False})
