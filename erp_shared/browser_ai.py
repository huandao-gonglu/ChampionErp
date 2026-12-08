"""浏览器模型的纯配置与返回形状。"""
from dataclasses import dataclass
import hashlib
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .desktop import local_configuration_fingerprint, local_fields_for_connection_type

CANVAS_PREVIEW_WAIT_SECONDS = 95
CANVAS_MAX_CONCURRENCY_MIN = 1
CANVAS_MAX_CONCURRENCY_MAX = 8
DEFAULT_GEMINI_CANVAS_URL = "https://gemini.google.com/share/a3adc37e7008"
DEFAULT_GEMINI_CANVAS_IMAGE_MODEL = "gemini-3.1-flash-image-preview"
DEFAULT_GEMINI_CANVAS_THINKING_LEVEL = "high"
GEMINI_CANVAS_IMAGE_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "gemini-3.1-flash-image-preview",
        "label": "Gemini 3.1 Flash Image（Canvas 默认）",
        "supports_thinking_level": True,
        "description": "当前 Gemini Canvas 实测可用生图模型，支持切换极简/深度思考；如需尝试其他模型，可切换下方「自定义模型名」。",
    },
)
GEMINI_CANVAS_THINKING_LEVELS: tuple[dict[str, str], ...] = (
    {
        "value": "",
        "label": "默认（推荐 · 深度 High 视觉自检）",
        "description": "默认启用深度视觉自检（2~3 轮推理），搭配精简提示词约 30~46 秒/张，复杂海报去字与多配件还原最稳。",
    },
    {
        "value": "high",
        "label": "深度（High · 视觉自检）",
        "description": "显式启用 2~3 轮内部视觉自检，显著减少多配件畸变与中文残留。",
    },
    {
        "value": "minimal",
        "label": "极简（Minimal · 最快）",
        "description": "单轮快速出图（约 20~35 秒/张），适合简单纯白底微调；复杂多配件海报偶发结构畸变。",
    },
)
_ALLOWED_CANVAS_THINKING_LEVELS = frozenset({"", "minimal", "high"})
_CANVAS_MODEL_THINKING_SUPPORT = {
    item["id"]: bool(item.get("supports_thinking_level"))
    for item in GEMINI_CANVAS_IMAGE_MODELS
}
BROWSER_AI_MODE_MANAGED_PROFILE = "managed_profile"
BROWSER_AI_MODE_EXISTING_BROWSER = "existing_browser"
BROWSER_AI_MODES = (BROWSER_AI_MODE_MANAGED_PROFILE, BROWSER_AI_MODE_EXISTING_BROWSER)
BROWSER_AI_DEFAULT_PORT = int(os.environ.get("ERP_AI_BROWSER_DEBUG_PORT", "19333"))
BROWSER_AI_PROVIDER_URLS = {
    "chatgpt": "https://chatgpt.com/",
    "claude": "https://claude.ai/new",
    "gemini": "https://gemini.google.com/app",
    "perplexity": "https://www.perplexity.ai/",
}
BROWSER_AI_PROVIDER_PORT_OFFSETS = {
    "chatgpt": 0,
    "claude": 1,
    "gemini": 2,
    "perplexity": 3,
}


@dataclass(frozen=True)
class BrowserAiRunResult:
    text: str
    image_urls: list[str]
    provider: str
    browser_url: str
    profile_dir: str
    port: int
    ready: bool = True
    title: str = ""
    page_url: str = ""
    message: str = ""


def normalize_browser_provider(value: Any) -> str:
    text = str(value or "").strip().lower()
    aliases = {
        "openai": "chatgpt",
        "chat.openai": "chatgpt",
        "chat.openai.com": "chatgpt",
        "chatgpt.com": "chatgpt",
        "anthropic": "claude",
        "claude.ai": "claude",
        "google": "gemini",
        "bard": "gemini",
        "gemini.google.com": "gemini",
    }
    return aliases.get(text, text or "chatgpt")


def normalize_browser_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in BROWSER_AI_MODES else BROWSER_AI_MODE_MANAGED_PROFILE


def browser_ai_url(model: dict[str, Any]) -> str:
    explicit = str(model.get("browser_url") or model.get("url") or "").strip()
    if explicit.startswith(("http://", "https://")):
        return explicit
    provider = normalize_browser_provider(model.get("browser_provider"))
    url = BROWSER_AI_PROVIDER_URLS.get(provider, "")
    if not url:
        raise RuntimeError(f"浏览器 AI Provider {provider} 未配置网页入口，请填写 browser_url。")
    return url


def browser_ai_profile_dir(app_dir: Path | str, model: dict[str, Any]) -> Path:
    provider = _safe_path_segment(normalize_browser_provider(model.get("browser_provider")), "chatgpt")
    profile = _safe_path_segment(str(model.get("browser_profile") or "").strip() or "default", "default")
    return Path(app_dir) / "browser_profile" / "ai" / provider / profile


def browser_ai_port(model: dict[str, Any]) -> int:
    explicit = str(model.get("browser_port") or "").strip()
    if explicit.isdigit():
        port = int(explicit)
        if 1 <= port <= 65535:
            return port
    provider = normalize_browser_provider(model.get("browser_provider"))
    if provider in BROWSER_AI_PROVIDER_PORT_OFFSETS:
        return BROWSER_AI_DEFAULT_PORT + BROWSER_AI_PROVIDER_PORT_OFFSETS[provider]
    digest = int(hashlib.sha1(provider.encode("utf-8", errors="ignore")).hexdigest()[:4], 16)
    return BROWSER_AI_DEFAULT_PORT + 10 + digest % 100



def _safe_path_segment(value: str, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return text[:80] or fallback


def normalize_canvas_url(value: Any, *, allow_empty: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        if allow_empty:
            return ""
        raise ValueError("请填写有效的 Gemini Canvas 项目地址（须为 https://gemini.google.com/share/... 或 /app/...）。")
    parsed = urlsplit(text)
    path_tail = ""
    for prefix in ("/share/", "/app/"):
        if parsed.path.startswith(prefix):
            path_tail = parsed.path[len(prefix):].strip("/")
            break
    if (
        parsed.scheme != "https"
        or parsed.hostname != "gemini.google.com"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.fragment
        or not path_tail
    ):
        raise ValueError("请填写有效的 Gemini Canvas 项目地址（须为 https://gemini.google.com/share/... 或 /app/...）。")
    return text


def is_canvas_model(model):
    return model.get('connection_type') == 'browser' and normalize_browser_provider(model.get('browser_provider')) == 'gemini'


def normalize_canvas_thinking_level(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"", "default", "auto"}:
        return ""
    if text in _ALLOWED_CANVAS_THINKING_LEVELS:
        return text
    raise ValueError("Gemini Canvas 思考深度仅支持默认、minimal 或 high。")


def normalize_canvas_max_concurrency(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().lower()
    if text in {"", "auto", "default", "0"}:
        return None
    try:
        parsed = int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Gemini Canvas 并发上限必须是 {CANVAS_MAX_CONCURRENCY_MIN}~{CANVAS_MAX_CONCURRENCY_MAX} 之间的整数，或留空自动计算。"
        ) from exc
    if parsed < CANVAS_MAX_CONCURRENCY_MIN or parsed > CANVAS_MAX_CONCURRENCY_MAX:
        raise ValueError(
            f"Gemini Canvas 并发上限必须在 {CANVAS_MAX_CONCURRENCY_MIN}~{CANVAS_MAX_CONCURRENCY_MAX} 之间。"
        )
    return parsed


def canvas_model_supports_thinking_level(model_name: Any) -> bool:
    name = str(model_name or "").strip().lower() or DEFAULT_GEMINI_CANVAS_IMAGE_MODEL
    if name in _CANVAS_MODEL_THINKING_SUPPORT:
        return _CANVAS_MODEL_THINKING_SUPPORT[name]
    if "pro" in name or "2.5" in name or "2.0" in name:
        return False
    return "flash-image" in name and "3" in name


def canvas_connection_defaults() -> dict[str, str]:
    """桌面执行器和设置页共用的公开预置，不含用户代理和登录资料。"""
    return {
        "browser_mode": BROWSER_AI_MODE_MANAGED_PROFILE, "browser_profile": "canvas",
        "browser_port": "", "browser_proxy": "", "browser_url": DEFAULT_GEMINI_CANVAS_URL,
    }


def resolve_local_settings(model, saved):
    if saved is not None:
        allowed = local_fields_for_connection_type(model.get("connection_type") if isinstance(model, dict) else "")
        return {key: value for key, value in saved.items() if key in allowed}
    if is_canvas_model(model):
        defaults = canvas_connection_defaults()
        if model.get("local_config_fingerprint") == local_configuration_fingerprint(defaults, connection_type="browser"):
            return defaults
    return {}
