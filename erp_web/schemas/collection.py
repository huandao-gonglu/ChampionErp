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


_EXTENSION_VERIFICATION_REASONS = frozenset({"", "LOGIN", "CAPTCHA", "SLIDER", "SECURITY", "ROBOT"})


def _is_1688_host(host: str | None) -> bool:
    normalized = str(host or "").strip().lower().rstrip(".")
    return normalized == "1688.com" or normalized.endswith(".1688.com")


class ExtensionSnapshotInput(BaseModel):
    """浏览器插件直接推送 1688 商品页 HTML 快照入采集箱的契约。"""

    model_config = ConfigDict(extra="ignore")

    source_url: str = Field(min_length=1, max_length=2048)
    final_url: str = Field(default="", max_length=2048)
    platform: Literal["1688"] = "1688"
    title: str = Field(default="", max_length=1000)
    html: str = Field(min_length=1, max_length=20_000_000)
    text: str = Field(default="", max_length=500_000)
    detail_html: str = Field(default="", max_length=10_000_000)
    image_urls: list[str] = Field(default_factory=list)
    frame_reason: str = Field(default="", max_length=32)
    claim_platforms: list[str] = Field(default_factory=list)

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str) -> str:
        raw = str(value or "").strip()
        parsed = AnyHttpUrl(raw)
        if parsed.username or parsed.password or "\\" in raw or any(ch.isspace() for ch in raw):
            raise ValueError("仅支持不含账号密码的 HTTP / HTTPS 商品链接。")
        if not _is_1688_host(parsed.host):
            raise ValueError("浏览器插件采集箱仅支持 1688 商品页，Ozon 商品请在插件内收藏后跳转 1688 找货源。")
        return str(parsed).partition("#")[0]

    @field_validator("final_url", mode="before")
    @classmethod
    def validate_final_url(cls, value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        parsed = AnyHttpUrl(raw)
        if parsed.username or parsed.password or "\\" in raw or any(ch.isspace() for ch in raw):
            raise ValueError("页面最终地址格式无效。")
        return str(parsed).partition("#")[0]

    @field_validator("platform", mode="before")
    @classmethod
    def normalize_platform(cls, value: Any) -> str:
        text = str(value or "1688").strip().lower()
        if text != "1688":
            raise ValueError("浏览器插件采集箱仅支持 1688 商品页，Ozon 商品请在插件内收藏后跳转 1688 找货源。")
        return "1688"

    @field_validator("title", mode="before")
    @classmethod
    def coerce_title(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("html")
    @classmethod
    def require_non_blank_html(cls, value: str) -> str:
        if not str(value or "").strip():
            raise ValueError("缺少 1688 商品页 HTML 快照内容。")
        return value

    @field_validator("text", "detail_html", mode="before")
    @classmethod
    def coerce_optional_body(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value)

    @field_validator("frame_reason", mode="before")
    @classmethod
    def normalize_frame_reason(cls, value: Any) -> str:
        reason = str(value or "").strip().upper()
        return reason if reason in _EXTENSION_VERIFICATION_REASONS else ""

    @field_validator("image_urls", mode="before")
    @classmethod
    def validate_image_urls(cls, value: Any) -> list[str]:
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
            if len(cleaned) >= 120:
                break
        return cleaned

    @field_validator("claim_platforms", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if str(v or "").strip()][:40]
