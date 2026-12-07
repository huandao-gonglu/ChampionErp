"""模型默认值、功能绑定生成配置与 Pydantic ModelSettings 参数映射。"""

from __future__ import annotations

import math
from typing import Any

from pydantic_ai.profiles import merge_profile

from .ai_provider_catalog import (
    PROVIDER_FAMILY_ALIBABA,
    PROVIDER_FAMILY_ANTHROPIC,
    PROVIDER_FAMILY_DEEPSEEK,
    PROVIDER_FAMILY_GENERIC_OPENAI,
    PROVIDER_FAMILY_GOOGLE,
    PROVIDER_FAMILY_OPENAI,
    PROVIDER_FAMILY_OMLX,
    PROVIDER_ID_OPENAI,
    custom_gateway_model_profile,
    provider_family_for_model,
    provider_model_profile,
)

API_STYLE_OPENAI_COMPATIBLE = "openai_compatible"
API_STYLE_OPENAI_RESPONSES = "openai_responses"
CONNECTION_TYPE_API = "api"

FORBIDDEN_PYDANTIC_PROTOCOL_FIELDS = frozenset(
    {
        "input",
        "instructions",
        "messages",
        "model",
        "parallel_tool_calls",
        "response_format",
        "stream",
        "text",
        "tool_choice",
        "tools",
    }
)

REASONING_MODE_DISABLED = "disabled"
REASONING_MODE_ENABLED = "enabled"
REASONING_MODES = (REASONING_MODE_DISABLED, REASONING_MODE_ENABLED)
REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")

# 文案生成与类目匹配属于高频批量结构化任务，在用户未显式配置推理策略时默认使用
# 低/关闭 Thinking，兼顾吞吐与稳定性；功能绑定、模型开关或自定义请求体均可显式覆盖。
LOW_THINKING_USE_CASES = frozenset(
    {
        "copy.generate",
        "category.product_match",
    }
)
_EXPLICIT_REASONING_BODY_FIELDS = frozenset(
    {
        "reasoning",
        "reasoning_effort",
        "thinking",
        "enable_thinking",
        "thinking_budget",
        "anthropic_thinking",
        "google_thinking_config",
    }
)


def has_explicit_reasoning_config(
    model: dict[str, Any],
    settings: dict[str, Any] | None,
) -> bool:
    """判断用户是否在功能绑定、模型开关或自定义请求体中显式指定了推理设置。"""

    if isinstance(settings, dict) and settings.get("reasoning") not in (None, "", {}):
        return True
    if isinstance(model.get("thinking_enabled"), bool):
        return True
    extra = model.get("extra") if isinstance(model.get("extra"), dict) else {}
    request_body = extra.get("request_body")
    if isinstance(request_body, dict):
        if _EXPLICIT_REASONING_BODY_FIELDS.intersection(request_body.keys()):
            return True
        template_kwargs = request_body.get("chat_template_kwargs")
        if isinstance(template_kwargs, dict) and (
            "enable_thinking" in template_kwargs or "reasoning_effort" in template_kwargs
        ):
            return True
    return False


def apply_default_low_thinking_settings(
    model: dict[str, Any],
    model_settings: dict[str, Any],
    *,
    provider_family: str,
    api_style: str,
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """为支持思考的模型应用默认低/关闭推理设置；非思考模型与未知兼容网关保持原样。"""

    if str(model.get("connection_type") or CONNECTION_TYPE_API).strip().lower() != CONNECTION_TYPE_API:
        return model_settings
    if provider_family == PROVIDER_FAMILY_GENERIC_OPENAI:
        return model_settings
    resolved_profile = profile or {}
    if not resolved_profile.get("supports_thinking", False):
        return model_settings

    always_thinking = bool(resolved_profile.get("thinking_always_enabled", False))
    updated = dict(model_settings)
    if provider_family in {PROVIDER_FAMILY_OPENAI, PROVIDER_FAMILY_DEEPSEEK}:
        if not always_thinking and bool(
            resolved_profile.get("openai_supports_reasoning_effort_none", False)
        ):
            updated["thinking"] = False
        else:
            updated["thinking"] = "low"
        return updated
    if provider_family in {PROVIDER_FAMILY_ANTHROPIC, PROVIDER_FAMILY_GOOGLE}:
        updated["thinking"] = "low" if always_thinking else False
        return updated
    if provider_family == PROVIDER_FAMILY_OMLX:
        if always_thinking:
            return model_settings
        extra_body = dict(updated.get("extra_body") or {})
        raw_kwargs = extra_body.get("chat_template_kwargs")
        template_kwargs = dict(raw_kwargs) if isinstance(raw_kwargs, dict) else {}
        template_kwargs["enable_thinking"] = False
        extra_body["chat_template_kwargs"] = template_kwargs
        updated["extra_body"] = extra_body
        return updated
    if provider_family == PROVIDER_FAMILY_ALIBABA:
        if always_thinking:
            return model_settings
        extra_body = dict(updated.get("extra_body") or {})
        if api_style == API_STYLE_OPENAI_RESPONSES:
            extra_body["reasoning"] = {"effort": "none"}
        else:
            extra_body["enable_thinking"] = False
        updated["extra_body"] = extra_body
        return updated
    return model_settings

def _optional_float(value: Any, *, field: str, minimum: float, maximum: float) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是数字。")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是数字。") from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(f"{field} 必须在 {minimum:g} 到 {maximum:g} 之间。")
    return number


def _optional_positive_int(value: Any, *, field: str, maximum: int = 1_000_000) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是正整数。")
    text = str(value).strip()
    try:
        number = int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须是正整数。") from exc
    if str(number) != text and not (isinstance(value, int) and not isinstance(value, bool)):
        raise ValueError(f"{field} 必须是正整数。")
    if number <= 0 or number > maximum:
        raise ValueError(f"{field} 必须在 1 到 {maximum} 之间。")
    return number


def normalize_generation_settings(value: Any) -> dict[str, Any]:
    """归一化 provider-neutral 生成配置；空字段表示继承调用方默认值。"""

    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("AI 功能绑定 generation 必须是 JSON object。")
    unknown = sorted(set(value) - {"temperature", "max_output_tokens", "reasoning"})
    if unknown:
        raise ValueError("AI 功能绑定 generation 含有未知字段：" + ", ".join(unknown))

    normalized: dict[str, Any] = {}
    temperature = _optional_float(
        value.get("temperature"),
        field="AI 功能绑定 temperature",
        minimum=0,
        maximum=2,
    )
    if temperature is not None:
        normalized["temperature"] = temperature
    max_output_tokens = _optional_positive_int(
        value.get("max_output_tokens"),
        field="AI 功能绑定 max_output_tokens",
    )
    if max_output_tokens is not None:
        normalized["max_output_tokens"] = max_output_tokens

    raw_reasoning = value.get("reasoning")
    if raw_reasoning not in (None, "", {}):
        if not isinstance(raw_reasoning, dict):
            raise ValueError("AI 功能绑定 reasoning 必须是 JSON object。")
        unknown_reasoning = sorted(
            set(raw_reasoning) - {"mode", "effort", "budget_tokens"}
        )
        if unknown_reasoning:
            raise ValueError(
                "AI 功能绑定 reasoning 含有未知字段："
                + ", ".join(unknown_reasoning)
            )
        mode = str(raw_reasoning.get("mode") or "").strip().lower()
        effort = str(raw_reasoning.get("effort") or "").strip().lower()
        budget_tokens = _optional_positive_int(
            raw_reasoning.get("budget_tokens"),
            field="AI 功能绑定 reasoning.budget_tokens",
        )
        if mode and mode not in REASONING_MODES:
            raise ValueError("AI 功能绑定 reasoning.mode 只支持 disabled 或 enabled。")
        if effort and effort not in REASONING_EFFORTS:
            raise ValueError(
                "AI 功能绑定 reasoning.effort 只支持 "
                + ", ".join(REASONING_EFFORTS)
                + "。"
            )
        if (effort or budget_tokens is not None) and not mode:
            mode = REASONING_MODE_ENABLED
        if mode == REASONING_MODE_DISABLED and (effort or budget_tokens is not None):
            raise ValueError("关闭推理时不能同时设置推理强度或推理预算。")
        reasoning: dict[str, Any] = {}
        if mode:
            reasoning["mode"] = mode
        if effort:
            reasoning["effort"] = effort
        if budget_tokens is not None:
            reasoning["budget_tokens"] = budget_tokens
        if reasoning:
            normalized["reasoning"] = reasoning
    return normalized


def generation_capabilities(model: dict[str, Any]) -> dict[str, Any]:
    """描述当前连接能够确定映射的统一生成字段。"""

    connection_type = str(model.get("connection_type") or "api").strip().lower()
    api_style = str(model.get("api_style") or API_STYLE_OPENAI_COMPATIBLE).strip().lower()
    family = provider_family_for_model(model)
    provider_id = str(model.get("provider_id") or "").strip().lower()
    if connection_type != CONNECTION_TYPE_API:
        return {
            "status": "unsupported",
            "provider_id": provider_id,
            "temperature": {"status": "unsupported"},
            "max_output_tokens": {"status": "unsupported"},
            "reasoning": {
                "status": "unsupported",
                "modes": [],
                "efforts": [],
                "supports_budget_tokens": False,
                "note": "当前 CLI / 浏览器适配器没有可验证的统一生成参数通道。",
            },
        }

    base: dict[str, Any] = {
        "status": "supported",
        "provider_id": provider_id,
        "api_style": api_style,
        "temperature": {"status": "supported", "minimum": 0, "maximum": 2},
        "max_output_tokens": {"status": "supported", "minimum": 1},
    }
    if family == PROVIDER_FAMILY_GENERIC_OPENAI:
        base["reasoning"] = {
            "status": "unknown",
            "modes": [],
            "efforts": [],
            "supports_budget_tokens": False,
            "note": "通用兼容接口没有统一的推理字段；请选择准确厂商后才能配置。",
        }
        return base
    if family == PROVIDER_FAMILY_OPENAI:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": ["minimal", "low", "medium", "high", "xhigh"],
            "supports_budget_tokens": False,
            "thinking_always_enabled": model_thinking_always_enabled(model),
            "note": "参数会按当前 API 协议转换；具体模型是否接受该强度仍由服务商校验。",
        }
        return base
    if family == PROVIDER_FAMILY_ANTHROPIC:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": ["minimal", "low", "medium", "high", "xhigh"],
            "supports_budget_tokens": True,
            "thinking_always_enabled": model_thinking_always_enabled(model),
            "note": "由 Pydantic AI 原生 Anthropic 协议转换思考开关、强度或预算（budget_tokens）。",
        }
        return base
    if family == PROVIDER_FAMILY_GOOGLE:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": ["minimal", "low", "medium", "high", "xhigh"],
            "supports_budget_tokens": True,
            "thinking_always_enabled": model_thinking_always_enabled(model),
            "note": "由 Pydantic AI 原生 Gemini 协议按模型转换为 thinking_level 或 thinking_budget。",
        }
        return base
    if family == PROVIDER_FAMILY_DEEPSEEK:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": ["minimal", "low", "medium", "high", "xhigh"],
            "supports_budget_tokens": False,
            "thinking_always_enabled": model_thinking_always_enabled(model),
            "note": "由 Pydantic AI 统一 Thinking 转换为 reasoning_effort；具体模型是否支持关闭思考由模型档案校验。",
        }
        return base
    if family == PROVIDER_FAMILY_OMLX:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": [],
            "supports_budget_tokens": False,
            "thinking_always_enabled": False,
            "note": "oMLX 支持通过模型聊天模板开启或关闭 Thinking。",
        }
        return base
    if api_style == API_STYLE_OPENAI_RESPONSES:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": list(REASONING_EFFORTS),
            "supports_budget_tokens": False,
            "thinking_always_enabled": False,
            "note": "Responses 使用 reasoning.effort；关闭推理转换为 effort=none。",
        }
    else:
        base["reasoning"] = {
            "status": "supported",
            "modes": list(REASONING_MODES),
            "efforts": [],
            "supports_budget_tokens": True,
            "thinking_always_enabled": False,
            "note": "Chat Completions 使用 enable_thinking 和 thinking_budget。",
        }
    return base


def model_thinking_always_enabled(model: dict[str, Any]) -> bool:
    """按原生模型档案与本地补齐判断模型是否强制开启 Thinking（不支持关闭）。"""

    if str(model.get("connection_type") or CONNECTION_TYPE_API).strip().lower() != CONNECTION_TYPE_API:
        return False
    family = provider_family_for_model(model)
    if family not in {
        PROVIDER_FAMILY_OPENAI,
        PROVIDER_FAMILY_DEEPSEEK,
        PROVIDER_FAMILY_ANTHROPIC,
        PROVIDER_FAMILY_GOOGLE,
    }:
        return False
    model_name = str(model.get("model") or "").strip()
    if not model_name:
        return False
    provider_id = str(model.get("provider_id") or "").strip().lower()
    api_style = str(model.get("api_style") or API_STYLE_OPENAI_COMPATIBLE).strip().lower()
    base_profile = provider_model_profile(provider_id, model_name)
    if family in {PROVIDER_FAMILY_ANTHROPIC, PROVIDER_FAMILY_GOOGLE}:
        override = pydantic_native_model_profile_payload(model.get("capability_profiles"))
        merged = merge_profile(base_profile, override or None)
        return bool(merged.get("thinking_always_enabled", False))
    upstream = (
        custom_gateway_model_profile(
            provider_id,
            base_url=str(model.get("base_url") or "").strip(),
            model_name=model_name,
        )
        if provider_id == PROVIDER_ID_OPENAI
        else None
    )
    override = (
        pydantic_openai_responses_profile_payload(
            family,
            model_name,
            capability_profiles=model.get("capability_profiles"),
        )
        if api_style == API_STYLE_OPENAI_RESPONSES
        else pydantic_openai_chat_profile_payload(
            family,
            model_name,
            capability_profiles=model.get("capability_profiles"),
        )
    )
    merged = merge_profile(base_profile, upstream, override or None)
    return bool(merged.get("thinking_always_enabled", False))


def normalize_chat_effort_to_reasoning(value: Any) -> dict[str, Any] | None:
    """将对话命令行 `/effort` 值归一为统一的 generation.reasoning 配置；default 返回 None。"""

    if not isinstance(value, str):
        raise ValueError("思考深度必须是字符串。")
    normalized = value.strip().lower()
    if normalized in {"", "default"}:
        return None
    if normalized in {"off", REASONING_MODE_DISABLED}:
        return {"mode": REASONING_MODE_DISABLED}
    if normalized in {"on", REASONING_MODE_ENABLED}:
        return {"mode": REASONING_MODE_ENABLED}
    if normalized in REASONING_EFFORTS:
        return {"mode": REASONING_MODE_ENABLED, "effort": normalized}
    raise ValueError(
        "思考深度只支持 default、off、on、"
        + "、".join(REASONING_EFFORTS)
        + "。"
    )


def validate_reasoning_for_model(
    model: dict[str, Any],
    reasoning: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """校验 reasoning 配置与目标模型（含强制思考档案）兼容。"""

    if reasoning is None:
        return None
    normalized = validate_generation_settings_for_model(model, {"reasoning": reasoning})
    resolved = normalized.get("reasoning")
    if not isinstance(resolved, dict) or not resolved:
        return None
    if (
        resolved.get("mode") == REASONING_MODE_DISABLED
        and model_thinking_always_enabled(model)
    ):
        label = str(model.get("name") or model.get("model") or model.get("id") or "当前模型").strip()
        raise ValueError(f"模型「{label}」不支持关闭思考。")
    return resolved


def _validate_reasoning_mapping(
    model: dict[str, Any], reasoning: dict[str, Any]
) -> tuple[str, str]:
    family = provider_family_for_model(model)
    api_style = str(model.get("api_style") or API_STYLE_OPENAI_COMPATIBLE).strip().lower()
    if family == PROVIDER_FAMILY_GENERIC_OPENAI:
        raise ValueError(
            "当前服务商尚未定义统一推理参数映射，无法安全转换推理参数。"
        )
    effort = str(reasoning.get("effort") or "").strip().lower()
    budget_tokens = reasoning.get("budget_tokens")
    if family in {PROVIDER_FAMILY_OPENAI, PROVIDER_FAMILY_DEEPSEEK}:
        label = "DeepSeek" if family == PROVIDER_FAMILY_DEEPSEEK else "OpenAI"
        if budget_tokens is not None:
            raise ValueError(f"{label} 映射不支持统一的 reasoning.budget_tokens。")
        if effort == "max":
            raise ValueError(f"{label} 映射不支持 max 推理强度。")
    elif family in {PROVIDER_FAMILY_ANTHROPIC, PROVIDER_FAMILY_GOOGLE}:
        label = "Anthropic" if family == PROVIDER_FAMILY_ANTHROPIC else "Google Gemini"
        if effort == "max":
            raise ValueError(f"{label} 映射不支持 max 推理强度。")
        if effort and budget_tokens is not None:
            raise ValueError(f"{label} 映射不能同时设置推理强度和推理预算，请二选一。")
    elif family == PROVIDER_FAMILY_OMLX:
        if effort or budget_tokens is not None:
            raise ValueError("oMLX 当前只支持推理开关，不支持统一推理强度或预算。")
    elif api_style == API_STYLE_OPENAI_RESPONSES:
        if budget_tokens is not None:
            raise ValueError("阿里云 Responses 映射不支持 reasoning.budget_tokens。")
    elif effort:
        raise ValueError("阿里云 Chat Completions 映射不支持 reasoning.effort，请使用推理预算。")
    return family, api_style


def validate_generation_settings_for_model(
    model: dict[str, Any], settings: dict[str, Any] | None
) -> dict[str, Any]:
    """在保存和执行边界验证统一配置能够被选中模型明确转换。"""

    normalized = normalize_generation_settings(settings)
    if not normalized:
        return {}
    if str(model.get("connection_type") or "api").strip().lower() != CONNECTION_TYPE_API:
        raise ValueError("当前连接类型不支持功能绑定生成参数。")
    reasoning = normalized.get("reasoning")
    if isinstance(reasoning, dict):
        _validate_reasoning_mapping(model, reasoning)
    return normalized


def pydantic_model_settings_payload(
    model: dict[str, Any],
    settings: dict[str, Any] | None,
) -> dict[str, Any]:
    """把产品生成配置转换为 Pydantic AI 的公开 ModelSettings shape。

    本函数保持依赖无关，只返回普通字典；Pydantic 类型的构造仍由
    ``ai_model_factory`` 唯一负责。模型级 ``extra.request_body`` 中已被统一
    generation 接管的字段会被移除。覆盖顺序为功能绑定、模型 Thinking
    默认值、自定义请求 JSON；均未设置时使用服务商默认行为。
    """

    normalized = validate_generation_settings_for_model(model, settings)
    if "reasoning" not in normalized and isinstance(model.get("thinking_enabled"), bool):
        normalized["reasoning"] = {
            "mode": (
                REASONING_MODE_ENABLED
                if model["thinking_enabled"]
                else REASONING_MODE_DISABLED
            )
        }
    extra = model.get("extra") if isinstance(model.get("extra"), dict) else {}
    if "provider_max_retries" in extra:
        raise ValueError(
            "extra.provider_max_retries 已退役；Provider client 生命周期和重试策略"
            "由 Pydantic AI 统一持有。"
        )
    request_body = extra.get("request_body")
    extra_body = dict(request_body) if isinstance(request_body, dict) else {}
    forbidden = sorted(FORBIDDEN_PYDANTIC_PROTOCOL_FIELDS & extra_body.keys())
    if forbidden:
        raise ValueError(
            "模型级 extra.request_body 不得覆盖 Pydantic 请求协议字段："
            + ", ".join(forbidden)
        )
    payload: dict[str, Any] = {}

    if "temperature" in normalized:
        payload["temperature"] = normalized["temperature"]
        extra_body.pop("temperature", None)
    if "max_output_tokens" in normalized:
        payload["max_tokens"] = normalized["max_output_tokens"]
        for alias in {"max_tokens", "max_completion_tokens", "max_output_tokens"}:
            extra_body.pop(alias, None)

    reasoning = normalized.get("reasoning")
    if isinstance(reasoning, dict):
        family, api_style = _validate_reasoning_mapping(model, reasoning)
        mode = str(reasoning.get("mode") or REASONING_MODE_ENABLED)
        effort = str(reasoning.get("effort") or "medium")
        budget_tokens = reasoning.get("budget_tokens")
        for field in (
            "reasoning",
            "reasoning_effort",
            "thinking",
            "enable_thinking",
            "thinking_budget",
            "anthropic_thinking",
            "google_thinking_config",
        ):
            extra_body.pop(field, None)
        if family == PROVIDER_FAMILY_OMLX:
            raw_template_kwargs = extra_body.get("chat_template_kwargs")
            if raw_template_kwargs is not None and not isinstance(raw_template_kwargs, dict):
                raise ValueError("oMLX 的 chat_template_kwargs 必须是 JSON 对象。")
            template_kwargs = dict(raw_template_kwargs or {})
            template_kwargs.pop("reasoning_effort", None)
            template_kwargs["enable_thinking"] = mode == REASONING_MODE_ENABLED
            extra_body["chat_template_kwargs"] = template_kwargs
        elif family == PROVIDER_FAMILY_ALIBABA:
            if api_style == API_STYLE_OPENAI_COMPATIBLE:
                extra_body["enable_thinking"] = mode == REASONING_MODE_ENABLED
                if mode == REASONING_MODE_ENABLED and budget_tokens is not None:
                    extra_body["thinking_budget"] = budget_tokens
            else:
                extra_body["reasoning"] = {
                    "effort": (
                        "none"
                        if mode == REASONING_MODE_DISABLED
                        else effort
                    )
                }
        elif family == PROVIDER_FAMILY_ANTHROPIC and mode == REASONING_MODE_ENABLED and budget_tokens is not None:
            payload["anthropic_thinking"] = {
                "type": "enabled",
                "budget_tokens": budget_tokens,
            }
        elif family == PROVIDER_FAMILY_GOOGLE and mode == REASONING_MODE_ENABLED and budget_tokens is not None:
            payload["google_thinking_config"] = {
                "include_thoughts": True,
                "thinking_budget": budget_tokens,
            }
        elif mode == REASONING_MODE_DISABLED:
            payload["thinking"] = False
        elif reasoning.get("effort"):
            payload["thinking"] = effort
        else:
            payload["thinking"] = True

    if extra_body:
        payload["extra_body"] = extra_body
    return payload


def _probed_profile_overrides(
    capability_profiles: dict[str, Any] | None,
    *,
    api_style: str,
) -> dict[str, Any]:
    """把真实探测到的协议行为覆写到 Pydantic AI 原生 OpenAIModelProfile。

    用于填补中转网关、新模型别名或本地模型不在 SDK 静态名称表中的盲区；
    不替代或重写 Pydantic AI 的原生协议适配，上游识别后覆写自动无副作用。
    """
    profiles = capability_profiles if isinstance(capability_profiles, dict) else {}
    overrides: dict[str, Any] = {}
    tool_profile = profiles.get("tool_calling")
    if isinstance(tool_profile, dict) and tool_profile.get("supports_tool_choice_required") is False:
        overrides["openai_supports_tool_choice_required"] = False
    if any(
        isinstance(item, dict) and item.get("observed_thinking") is True
        for item in profiles.values()
    ):
        overrides["supports_thinking"] = True
        overrides["openai_reasoning_enabled_by_default"] = True
        if api_style == API_STYLE_OPENAI_RESPONSES:
            overrides["openai_supports_reasoning"] = True
    return overrides


def _is_deepseek_flash_model(model_name: str) -> bool:
    normalized = str(model_name or "").strip().lower()
    if normalized.startswith("deepseek/"):
        normalized = normalized.split("/", 1)[1]
    return normalized == "deepseek-flash"


def _is_openai_gpt6_model(model_name: str) -> bool:
    normalized = str(model_name or "").strip().lower()
    if normalized.startswith("openai/"):
        normalized = normalized.split("/", 1)[1]
    return normalized == "gpt-6" or normalized.startswith(("gpt-6-", "gpt-6."))


def pydantic_openai_chat_profile_payload(
    provider_family: str,
    model_name: str = "",
    *,
    capability_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回 Chat Model 的公开 profile 覆盖，同时集中厂商 wire 字段语义。"""

    family = str(provider_family or "").strip().lower()
    payload: dict[str, Any] = {}
    if family != PROVIDER_FAMILY_OPENAI:
        payload["openai_chat_supports_max_completion_tokens"] = False
    if (
        family in {PROVIDER_FAMILY_DEEPSEEK, PROVIDER_FAMILY_OPENAI}
        and _is_deepseek_flash_model(model_name)
    ):
        # Pydantic AI 2.44.0 的 DeepSeekProvider.model_profile 仅按 deepseek-v4-* 识别，
        # 尚未收录默认思考别名 deepseek-flash；上游原生支持后可移除此条补齐。
        payload.update(
            {
                "supports_thinking": True,
                "openai_reasoning_enabled_by_default": True,
                "openai_supports_forced_tool_choice_with_thinking": False,
            }
        )
    if family == PROVIDER_FAMILY_OPENAI and _is_openai_gpt6_model(model_name):
        # Pydantic AI 2.44.0 的 openai_model_profile 仅收录了 gpt-6-astra，
        # 尚未收录 gpt-6.2-sol 等后续 GPT-6 系列思考档案；升级到原生支持的 SDK 版本后可移除。
        payload.update(
            {
                "supports_thinking": True,
                "thinking_always_enabled": True,
                "openai_supports_encrypted_reasoning_content": True,
                "openai_supports_reasoning": True,
                "openai_reasoning_enabled_by_default": True,
                "openai_supports_reasoning_effort_none": False,
                "openai_supports_minimal_reasoning_effort": False,
                "openai_supports_phase": True,
                "openai_supports_prompt_cache_breakpoints": True,
            }
        )
    payload.update(
        _probed_profile_overrides(
            capability_profiles, api_style=API_STYLE_OPENAI_COMPATIBLE
        )
    )
    return payload


def pydantic_openai_responses_profile_payload(
    provider_family: str,
    model_name: str,
    *,
    capability_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回 Responses Model 的厂商能力覆盖。"""

    family = str(provider_family or "").strip().lower()
    normalized_model = str(model_name or "").strip().lower()
    payload: dict[str, Any] = {}
    if family == PROVIDER_FAMILY_ALIBABA and normalized_model.startswith("qwen"):
        # 百炼 Qwen 思考模式只接受 tool_choice=auto/none。声明不支持强制
        # tool choice 后，Pydantic AI 会把严格工具输出所需的 required 降级为 auto。
        payload["openai_supports_tool_choice_required"] = False
    if (
        family in {PROVIDER_FAMILY_DEEPSEEK, PROVIDER_FAMILY_OPENAI}
        and _is_deepseek_flash_model(model_name)
    ):
        # 与 Chat 一致，补齐 Pydantic AI 2.44.0 尚未收录的 deepseek-flash 思考档案。
        payload.update(
            {
                "supports_thinking": True,
                "openai_supports_reasoning": True,
                "openai_reasoning_enabled_by_default": True,
                "openai_supports_forced_tool_choice_with_thinking": False,
            }
        )
    if family == PROVIDER_FAMILY_OPENAI and _is_openai_gpt6_model(model_name):
        # 与 Chat 一致，补齐 Pydantic AI 2.44.0 尚未收录的 GPT-6 系列思考档案；
        # 升级到原生支持 gpt-6.2-* 的 SDK 版本后可移除。
        payload.update(
            {
                "supports_thinking": True,
                "thinking_always_enabled": True,
                "openai_supports_encrypted_reasoning_content": True,
                "openai_supports_reasoning": True,
                "openai_reasoning_enabled_by_default": True,
                "openai_supports_reasoning_effort_none": False,
                "openai_responses_supports_reasoning_mode": True,
                "openai_responses_supports_reasoning_context": True,
                "openai_supports_minimal_reasoning_effort": False,
                "openai_supports_phase": True,
                "openai_supports_prompt_cache_breakpoints": True,
            }
        )
    payload.update(
        _probed_profile_overrides(
            capability_profiles, api_style=API_STYLE_OPENAI_RESPONSES
        )
    )
    return payload


def pydantic_native_model_profile_payload(
    capability_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """为原生 Anthropic / Google 模型提供基于探测观测的最小 profile 覆盖。"""

    profiles = capability_profiles if isinstance(capability_profiles, dict) else {}
    if any(
        isinstance(item, dict) and item.get("observed_thinking") is True
        for item in profiles.values()
    ):
        return {"supports_thinking": True}
    return {}


__all__ = [
    "FORBIDDEN_PYDANTIC_PROTOCOL_FIELDS",
    "LOW_THINKING_USE_CASES",
    "apply_default_low_thinking_settings",
    "generation_capabilities",
    "has_explicit_reasoning_config",
    "model_thinking_always_enabled",
    "normalize_chat_effort_to_reasoning",
    "normalize_generation_settings",
    "pydantic_model_settings_payload",
    "pydantic_native_model_profile_payload",
    "pydantic_openai_chat_profile_payload",
    "pydantic_openai_responses_profile_payload",
    "validate_generation_settings_for_model",
    "validate_reasoning_for_model",
]
