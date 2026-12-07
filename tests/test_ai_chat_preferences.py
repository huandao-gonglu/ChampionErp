"""对话命令行 `/model` 与 `/effort` 后端接口与配置原子保存回归测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from erp_web.app_config import default_app_config
from erp_web.context import AppPaths, bind_context
from erp_web.db import ErpDatabase
from erp_web.facades import auth_config_facade
from erp_web.http_route_units import auth_config_routes
from erp_web.schemas.requests import RequestValidationError, validate_request_payload
from erp_web.services import ai_generation_settings, ai_model_factory, config_queries
from erp_web.stores.config_store import ConfigStore


def _sample_models() -> list[dict]:
    return [
        {
            "id": "gpt54",
            "name": "GPT 5.4",
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_responses",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-gpt54",
            "model": "gpt-5.4",
            "capabilities": ["chat", "json", "tool_calling", "image_understanding"],
            "enabled": True,
        },
        {
            "id": "gpt5_always",
            "name": "GPT 5",
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_responses",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-gpt5",
            "model": "gpt-5",
            "capabilities": ["chat", "json", "tool_calling"],
            "enabled": True,
        },
        {
            "id": "claude_sonnet",
            "name": "Claude Sonnet",
            "connection_type": "api",
            "provider_id": "anthropic",
            "api_style": "anthropic_messages",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-test-claude",
            "model": "claude-sonnet-4-6",
            "capabilities": ["chat", "json", "tool_calling"],
            "enabled": True,
        },
        {
            "id": "qwen_responses",
            "name": "Qwen Max",
            "connection_type": "api",
            "provider_id": "alibaba",
            "api_style": "openai_responses",
            "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            "api_key": "sk-test-qwen",
            "model": "qwen-max",
            "capabilities": ["chat", "json", "tool_calling"],
            "enabled": True,
        },
        {
            "id": "local_omlx",
            "name": "本地 oMLX",
            "connection_type": "api",
            "provider_id": "omlx",
            "api_style": "openai_compatible",
            "base_url": "http://127.0.0.1:8000/v1",
            "api_key": "sk-test-omlx",
            "model": "qwen3-32b",
            "capabilities": ["chat", "tool_calling"],
            "enabled": True,
        },
        {
            "id": "no_tools",
            "name": "纯文本模型",
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_compatible",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-notools",
            "model": "gpt-4o-mini",
            "capabilities": ["chat"],
            "enabled": True,
        },
        {
            "id": "disabled_chat",
            "name": "已停用模型",
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_compatible",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-disabled",
            "model": "gpt-4o",
            "capabilities": ["chat", "tool_calling"],
            "enabled": False,
        },
        {
            "id": "image_only",
            "name": "图片模型",
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_compatible",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-img",
            "model": "gpt-image-1",
            "capabilities": ["image_generate", "image_edit"],
            "enabled": True,
        },
    ]


def _make_store(tmp_path):
    paths = AppPaths.from_app_dir(tmp_path)
    db = ErpDatabase(tmp_path / "erp.sqlite3")
    store = ConfigStore(paths, db)
    cfg = default_app_config()
    cfg["ai_models"] = _sample_models()
    cfg["ai_use_case_bindings"] = {
        "global.chat": {
            "model_id": "gpt54",
            "timeout_override_seconds": 120,
            "generation": {"temperature": 0.4},
        },
        "image.translate": {"model_id": "image_only"},
    }
    store.save_app_config(cfg)
    ctx = SimpleNamespace(paths=paths, config=store, db=db)
    return store, ctx


def test_model_settings_exposes_reasoning_capabilities_and_always_thinking_without_secrets(tmp_path) -> None:
    _, ctx = _make_store(tmp_path)
    result = config_queries.model_settings(ctx, None)
    serialized = json.dumps(result, ensure_ascii=False)
    assert "sk-test-" not in serialized
    assert "https://api.openai.com" not in serialized

    by_id = {row["id"]: row for row in result["models"]}
    assert by_id["gpt54"]["generation_capabilities"]["reasoning"]["thinking_always_enabled"] is False
    assert by_id["gpt5_always"]["generation_capabilities"]["reasoning"]["thinking_always_enabled"] is True
    assert by_id["qwen_responses"]["generation_capabilities"]["reasoning"]["efforts"] == [
        "minimal", "low", "medium", "high", "xhigh", "max"
    ]
    assert by_id["local_omlx"]["generation_capabilities"]["reasoning"]["efforts"] == []
    assert by_id["local_omlx"]["generation_capabilities"]["reasoning"]["modes"] == ["disabled", "enabled"]


def test_save_global_chat_preferences_switches_model_effort_and_resets_incompatible_reasoning(tmp_path) -> None:
    store, ctx = _make_store(tmp_path)

    # 1. 在 GPT 5.4 上设置 high 思考深度，保留温度、超时和其他功能绑定。
    res = store.save_global_chat_preferences(effort="high")
    assert res["reasoning_reset"] is False
    assert res["chat_binding"] == {
        "model_id": "gpt54",
        "timeout_override_seconds": 120,
        "generation": {
            "temperature": 0.4,
            "reasoning": {"mode": "enabled", "effort": "high"},
        },
    }
    assert res["bindings"]["image.translate"] == {"model_id": "image_only"}

    binding = ai_model_factory.create_pydantic_model_binding_for_use_case(
        tmp_path, res["app_config"], "global.chat"
    )
    assert binding.model_id == "gpt54"
    assert binding.model_settings["thinking"] == "high"

    # 2. 切换到同样支持 high 的 Claude Sonnet，保留思考深度设置。
    res = store.save_global_chat_preferences(model_id="claude_sonnet")
    assert res["reasoning_reset"] is False
    assert res["resolved_model"]["id"] == "claude_sonnet"
    assert res["chat_binding"]["generation"]["reasoning"] == {"mode": "enabled", "effort": "high"}

    # 3. 切换到仅支持开关的 oMLX，不兼容的 effort=high 自动重置为默认，保留 temperature。
    res = store.save_global_chat_preferences(model_id="local_omlx")
    assert res["reasoning_reset"] is True
    assert res["resolved_model"]["id"] == "local_omlx"
    assert res["chat_binding"]["generation"] == {"temperature": 0.4}

    # 4. 在 oMLX 上支持 on / off，不支持 high。
    res = store.save_global_chat_preferences(effort="on")
    assert res["chat_binding"]["generation"]["reasoning"] == {"mode": "enabled"}
    res = store.save_global_chat_preferences(effort="off")
    assert res["chat_binding"]["generation"]["reasoning"] == {"mode": "disabled"}
    with pytest.raises(ValueError, match="oMLX"):
        store.save_global_chat_preferences(effort="high")

    # 5. 当前为 off，切换到强制思考的 GPT 5 时自动重置思考覆盖，防止下轮对话报错。
    res = store.save_global_chat_preferences(model_id="gpt5_always")
    assert res["reasoning_reset"] is True
    assert "reasoning" not in res["chat_binding"]["generation"]

    # 6. 在 GPT 5 上手动设置 off 被明确拒绝，设置 low 正常生效。
    with pytest.raises(ValueError, match="不支持关闭思考"):
        store.save_global_chat_preferences(effort="off")
    res = store.save_global_chat_preferences(effort="low")
    assert res["chat_binding"]["generation"]["reasoning"] == {"mode": "enabled", "effort": "low"}

    # 7. 切到阿里云 Responses 支持 max；随后恢复自动匹配（model_id=""）回落到 gpt54，max 自动重置。
    store.save_global_chat_preferences(model_id="qwen_responses")
    res = store.save_global_chat_preferences(effort="max")
    assert res["chat_binding"]["generation"]["reasoning"] == {"mode": "enabled", "effort": "max"}
    res = store.save_global_chat_preferences(model_id="")
    assert "model_id" not in res["chat_binding"]
    assert res["resolved_model"]["id"] == "gpt54"
    assert res["reasoning_reset"] is True

    # 8. 在 Claude 上覆盖已有 budget_tokens 时平滑替换，不报互斥错误。
    with bind_context(ctx):
        cfg = store.load_app_config()
        cfg["ai_use_case_bindings"]["global.chat"] = {
            "model_id": "claude_sonnet",
            "generation": {"reasoning": {"mode": "enabled", "budget_tokens": 4096}},
        }
        store.save_app_config(cfg)
        payload, status = auth_config_facade.save_global_chat_preferences_payload({"effort": "medium"})
        assert status == 200
        assert payload["ok"] is True
        assert payload["chat_binding"]["generation"]["reasoning"] == {"mode": "enabled", "effort": "medium"}
        payload, status = auth_config_facade.save_global_chat_preferences_payload({"effort": "default"})
        assert status == 200
        assert "generation" not in payload["chat_binding"]


def test_chat_preferences_rejects_invalid_models_and_payloads(tmp_path) -> None:
    store, ctx = _make_store(tmp_path)

    with pytest.raises(ValueError, match="不存在或未启用"):
        store.save_global_chat_preferences(model_id="disabled_chat")
    with pytest.raises(ValueError, match="不存在或未启用"):
        store.save_global_chat_preferences(model_id="missing_model")
    with pytest.raises(ValueError, match="Function Call"):
        store.save_global_chat_preferences(model_id="no_tools")
    with pytest.raises(ValueError, match="思考深度只支持"):
        store.save_global_chat_preferences(effort="turbo")

    with bind_context(ctx):
        payload, status = auth_config_facade.save_global_chat_preferences_payload({"unknown": "x"})
        assert status == 400 and payload["ok"] is False

    # 校验 HTTP 请求契约允许 model_id="" 与 effort=""，但拒绝全空对象。
    assert "/api/ai/chat-preferences" in auth_config_routes.POST_HANDLERS
    assert validate_request_payload({"model_id": ""}, endpoint="/api/ai/chat-preferences") == {"model_id": ""}
    assert validate_request_payload({"effort": ""}, endpoint="/api/ai/chat-preferences") == {"effort": ""}
    with pytest.raises(RequestValidationError):
        validate_request_payload({}, endpoint="/api/ai/chat-preferences")


def test_model_thinking_always_enabled_handles_custom_gateway_and_gpt6() -> None:
    assert ai_generation_settings.model_thinking_always_enabled(
        {
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_responses",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-6.2-sol",
        }
    ) is True
    assert ai_generation_settings.model_thinking_always_enabled(
        {
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_compatible",
            "base_url": "https://newapi.example.com/v1",
            "model": "deepseek-reasoner",
        }
    ) is True
    assert ai_generation_settings.model_thinking_always_enabled(
        {
            "connection_type": "api",
            "provider_id": "openai",
            "api_style": "openai_compatible",
            "base_url": "https://newapi.example.com/v1",
            "model": "deepseek-flash",
        }
    ) is False
