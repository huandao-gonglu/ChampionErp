"""采集验证与商品推送的边界契约，不包含凭据或浏览器连接地址。"""
from typing import Any, Literal, NotRequired, TypedDict

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator


class DraftClaimTarget(TypedDict):
    """用户勾选的销售市场，语言必须与市场注册表一致。"""

    platform: str
    site: str
    language: str


class CollectionVerification(TypedDict):
    browser_tab_id: str
    source_url: str
    platform: str


class CollectionVerificationStatus(TypedDict):
    ok: bool
    status: Literal["waiting_verification", "loading", "ready", "unavailable"]
    message: str


class CollectionLinkInput(BaseModel):
    url: str
    mode: Literal['browser', 'api'] = 'browser'

    @field_validator('url')
    @classmethod
    def normalize_url(cls, value):
        url = AnyHttpUrl(value.strip())
        if url.username or url.password or '\\' in value or any(c.isspace() for c in value.strip()):
            raise ValueError('仅支持不含账号密码的 HTTP / HTTPS 商品链接。')
        return str(url).partition('#')[0]

    @field_validator('mode')
    @classmethod
    def supported_mode(cls, value, info):
        host = AnyHttpUrl(info.data['url']).host if 'url' in info.data else ''
        if value == 'api' and host != '1688.com' and not (host or '').endswith('.1688.com'):
            raise ValueError('API 采集仅支持 1688 商品链接。')
        return value


class LegacyCollectionLink(CollectionLinkInput):
    status: Literal['pending', 'failed', 'unconfirmed', 'waiting_verification', 'success'] = 'pending'
    title: str = ''
    image: str = ''
    productId: str = ''
    error: str = ''
    errorCode: str = ''
    nextAction: str = ''
    verification: dict[str, str] | None = None


class CollectionLinksAddResult(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)

    added: int = Field(ge=0, description='本次新加入待采集列表的链接数。')
    duplicates: int = Field(ge=0, description='跳过的重复链接数，已有记录保留原方式和状态。')
    urls: tuple[str, ...] = Field(description='规范化后的去重地址，包含已存在的链接。')


class CollectionLinkQuery(BaseModel):
    model_config = {'extra': 'forbid'}

    id: str = Field(min_length=1, max_length=64)


CollectionStatus = Literal['pending', 'running', 'waiting_verification', 'success', 'failed', 'unconfirmed']


class CollectionLink(TypedDict):
    id: str
    revision: int
    url: str
    mode: Literal['browser', 'api']
    status: CollectionStatus
    platform: str
    createdAt: str | None
    updatedAt: str
    title: NotRequired[str]
    productId: NotRequired[str]
    image: NotRequired[str]
    price: NotRequired[str]
    currency: NotRequired[str]
    skuCount: NotRequired[int]
    imageCount: NotRequired[int]
    partial: NotRequired[bool]
    error: NotRequired[str]
    errorCode: NotRequired[str]
    message: NotRequired[str]
    nextAction: NotRequired[str]
    screenshot: NotRequired[str]
    snapshot: NotRequired[str]


class CollectionLinkEvent(TypedDict):
    at: str
    status: CollectionStatus
    message: str
    code: str


class ExtensionSnapshotInput(BaseModel):
    """浏览器选品插件手动推送入采集箱的商品快照契约。"""

    model_config = ConfigDict(extra="ignore")

    source_url: str = Field(min_length=1, max_length=2048)
    title: str = Field(min_length=1, max_length=1000)
    platform: str = Field(default="", max_length=64)
    price: str = Field(default="", max_length=64)
    original_price: str = Field(default="", max_length=64)
    currency: str = Field(default="RUB", max_length=16)
    sku: str = Field(default="", max_length=128)
    brand: str = Field(default="", max_length=256)
    model: str = Field(default="", max_length=256)
    material: str = Field(default="", max_length=512)
    weight_kg: str = Field(default="", max_length=32)
    dimensions: dict[str, str] = Field(default_factory=dict)
    images: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    package_contents: list[str] = Field(default_factory=list)
    skus: list[dict[str, Any]] = Field(default_factory=list)
    variants: list[dict[str, Any]] = Field(default_factory=list)
    claim_platforms: list[str] = Field(default_factory=list)

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str) -> str:
        raw = str(value or "").strip()
        parsed = AnyHttpUrl(raw)
        if parsed.username or parsed.password or "\\" in raw or any(ch.isspace() for ch in raw):
            raise ValueError("仅支持不含账号密码的 HTTP / HTTPS 商品链接。")
        return str(parsed).partition("#")[0]

    @field_validator("title", "platform", "sku", "brand", "model", "material", "weight_kg", mode="before")
    @classmethod
    def coerce_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("price", "original_price", mode="before")
    @classmethod
    def coerce_price(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: Any) -> str:
        text = str(value or "RUB").strip().upper()
        return text or "RUB"

    @field_validator("dimensions", mode="before")
    @classmethod
    def normalize_dimensions(cls, value: Any) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        out: dict[str, str] = {}
        for key in ("length_cm", "width_cm", "height_cm"):
            raw = value.get(key)
            if raw not in (None, ""):
                out[key] = str(raw).strip()
        return out

    @field_validator("images", mode="before")
    @classmethod
    def validate_images(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            text = str(raw or "").strip()
            if not text or text in seen:
                continue
            try:
                parsed = AnyHttpUrl(text)
            except Exception:
                continue
            if parsed.username or parsed.password:
                continue
            normalized = str(parsed)
            if normalized in seen:
                continue
            seen.add(normalized)
            cleaned.append(normalized)
            if len(cleaned) >= 24:
                break
        return cleaned

    @field_validator("attributes", mode="before")
    @classmethod
    def normalize_attributes(cls, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        out: dict[str, Any] = {}
        for key, raw in value.items():
            name = str(key or "").strip()
            if not name or raw in (None, "", [], {}):
                continue
            if isinstance(raw, (str, int, float, bool)):
                out[name] = str(raw).strip() if isinstance(raw, str) else raw
            elif isinstance(raw, list):
                items = [str(v).strip() for v in raw if str(v or "").strip()]
                if items:
                    out[name] = ", ".join(items)
            if len(out) >= 120:
                break
        return out

    @field_validator("package_contents", "claim_platforms", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if str(v or "").strip()][:40]
