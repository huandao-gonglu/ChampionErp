from __future__ import annotations

import subprocess
import json
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, RetryPromptPart, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from erp_web.services.ai_model_factory import PydanticModelBinding
from erp_web.services.gemini_canvas_runtime import GeminiCanvasProvider

from erp_web.context import get_context
from erp_web.runtime_units import publish_helpers
from erp_web.services import (
    ai_gateway,
    ai_gateway_providers,
    ai_model_config,
    desktop_browser_service as browser_ai_runtime,
    copy_service,
)
from tests.runtime_test_utils import temp_app_context
from tests.ai_function_model_streaming import streaming_function_model


def _api_model() -> dict[str, object]:
    return {
        "id": "copy_model",
        "name": "Copy Model",
        "connection_type": "api",
        "provider": "OpenAI",
        "provider_id": "openai",
        "api_style": "openai_compatible",
        "api_key": "test-key",
        "base_url": "https://api.example.com/v1",
        "model": "gpt-test",
        "capabilities": ["chat", "json"],
        "enabled": True,
    }


def _patch_structured_copy(
    monkeypatch,
    payload: dict[str, object],
    *,
    writer=None,
) -> dict[str, object]:
    """使用真实 Pydantic Agent，只替换远端生成的模型响应。"""
    seen = {"requests": []}

    def generate(messages, info):
        seen["requests"].append(list(messages))
        seen["output_schema"] = info.model_request_parameters.output_object.json_schema
        seen["messages"] = [
            {"role": "user", "content": part.content}
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart)
        ]
        candidate = writer(messages, info) if writer else payload
        return ModelResponse(parts=[TextPart(json.dumps(candidate, ensure_ascii=False))])

    model = streaming_function_model(FunctionModel(generate))

    def binding(*_args, **_kwargs):
        seen["use_case"] = _args[2]
        return PydanticModelBinding(
            model=model, model_settings={"temperature": 0},
            model_id="bound_copy_model", model_name="test-copy",
            provider_id="test", provider_family="test", api_style="chat_completions",
            model_config={"provider": "Test Provider"},
        )

    monkeypatch.setattr(copy_service, "create_pydantic_model_binding_for_use_case", binding)
    return seen


def test_generate_copy_without_api_key_does_not_create_fallback_copy(
    app_dir: Path,
) -> None:
    result = copy_service.generate_copy(
        str(app_dir),
        {
            "name": "Manual test organizer",
            "materials": ["PP"],
            "attributes": {"结构": "Foldable"},
        },
        {
            "ai_models": [
                {
                    **_api_model(),
                    "api_key": "",
                    "api_key_env": "MISSING_TEST_API_KEY",
                }
            ]
        },
        target_market="mercadolibre",
        language="Spanish (Mexico)",
    )

    assert result["ok"] is False
    assert "API Key" in result["error"]
    assert result["copy"] == {}


def test_generate_copy_uses_bound_model_and_registry_language(
    app_dir: Path,
    monkeypatch,
) -> None:
    seen = _patch_structured_copy(
        monkeypatch,
        {
            "title": "Органайзер для дома",
            "description": "Компактный органайзер для хранения вещей дома.",
        },
    )

    result = copy_service.generate_copy(
        str(app_dir),
        {"name": "Manual organizer"},
        {"ai_models": []},
        target_market="ozon",
    )

    assert result["ok"] is True
    assert result["language"] == "ru-RU"
    assert result["provider"] == "Test Provider"
    assert "bullets" not in result["copy"]
    assert seen["use_case"] == "copy.generate"
    assert "global_title" not in seen["output_schema"]["properties"]


@pytest.mark.parametrize(
    ("platform", "title_limit"),
    [("mercadolibre", 60), ("ozon", 120), ("yandex", 120)],
)
@pytest.mark.parametrize("field", ["title", "alt_titles"])
def test_generate_copy_rejects_overlong_title_instead_of_truncating(
    app_dir: Path,
    monkeypatch,
    platform: str,
    title_limit: int,
    field: str,
) -> None:
    overlong_title = "я" * (title_limit + 1)
    payload = {"title": "Название", "description": "Описание товара."}
    payload[field] = [overlong_title] if field == "alt_titles" else overlong_title
    seen = _patch_structured_copy(monkeypatch, payload)

    result = copy_service.generate_copy(
        str(app_dir),
        {"name": "Manual organizer"},
        {"ai_models": []},
        target_market=platform,
        language="en-US",
    )

    assert result["ok"] is False
    assert result["copy"] == {}
    assert len(seen["requests"]) == 3
    feedback = [
        part.content
        for message in seen["requests"][-1]
        for part in message.parts
        if isinstance(part, RetryPromptPart)
    ]
    assert field in str(feedback)
    assert str(title_limit) in str(feedback)
    properties = seen["output_schema"]["properties"]
    assert properties["title"]["maxLength"] == title_limit
    assert properties["alt_titles"]["items"]["maxLength"] == title_limit


@pytest.mark.parametrize("field", ["title", "alt_titles"])
def test_overlong_copy_title_is_rewritten_before_saving(
    app_dir: Path, monkeypatch, field: str,
) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload

    context = get_context()
    product = context.products.save_product({
        "product_id": "copy-title-retry", "name": "挂牌",
        "drafts": {"yandex": {"enabled": True, "title": "原始标题", "language": "ru-RU"}},
    })
    draft_id = product["drafts"]["yandex"]["draft_id"]
    corrected = {
        "title": "я" * 120,
        "description": "Описание товара.",
        "alt_titles": ["а" * 120],
    }

    def writer(messages, _info):
        has_feedback = any(
            isinstance(part, RetryPromptPart)
            for message in messages for part in message.parts
        )
        if has_feedback:
            return corrected
        invalid = dict(corrected)
        invalid[field] = ["а" * 121] if field == "alt_titles" else "я" * 121
        return invalid

    seen = _patch_structured_copy(monkeypatch, corrected, writer=writer)
    response, status = generate_copy_payload({"draft_id": draft_id, "platform": "yandex"})

    assert status == 200
    assert response["copy"]["title"] == corrected["title"]
    assert response["copy"]["alt_titles"] == corrected["alt_titles"]
    assert len(seen["requests"]) == 2
    saved = context.products.load_draft_from_index(draft_id)["drafts"]["yandex"]
    assert saved["title"] == corrected["title"]


@pytest.mark.parametrize(
    "mercadolibre_draft",
    [
        {"site": "CBT"},
        {"target_sites": [{"platform": "mercadolibre", "site": "CBT"}]},
    ],
    ids=("draft-site", "target-sites"),
)
def test_generate_copy_for_cbt_requires_and_preserves_english_global_title(
    app_dir: Path,
    monkeypatch,
    mercadolibre_draft: dict[str, object],
) -> None:
    global_title = "Foldable Storage Organizer"
    seen = _patch_structured_copy(
        monkeypatch,
        {
            "global_title": global_title,
            "title": "Organizador de almacenamiento plegable",
            "description": "Organizador plegable para guardar artículos del hogar.",
        },
    )

    result = copy_service.generate_copy(
        str(app_dir),
        {
            "name": "Foldable storage organizer",
            "drafts": {"mercadolibre": mercadolibre_draft},
        },
        {"ai_models": []},
        target_market="mercadolibre",
        language="es-MX",
    )

    assert result["ok"] is True
    assert result["copy"]["global_title"] == global_title
    schema = seen["output_schema"]
    assert "global_title" in schema["required"]
    assert schema["properties"]["title"]["maxLength"] == 60
    assert schema["properties"]["alt_titles"]["items"]["maxLength"] == 60
    global_title_description = schema["properties"]["global_title"]["description"]
    assert "English" in global_title_description or "英文" in global_title_description
    user_prompt = next(
        message["content"]
        for message in seen["messages"]
        if message["role"] == "user"
    )
    assert "global_title" not in user_prompt


@pytest.mark.parametrize(
    ("global_title", "error_marker"),
    [(None, "global_title"), ("x" * 61, "60")],
    ids=("missing", "overlong"),
)
def test_generate_copy_for_cbt_rejects_invalid_global_title(
    app_dir: Path,
    monkeypatch,
    global_title: str | None,
    error_marker: str,
) -> None:
    payload: dict[str, object] = {
        "title": "Organizador plegable",
        "description": "Organizador plegable para el hogar.",
    }
    if global_title is not None:
        payload["global_title"] = global_title
    seen = _patch_structured_copy(monkeypatch, payload)

    result = copy_service.generate_copy(
        str(app_dir),
        {
            "name": "Foldable organizer",
            "drafts": {"mercadolibre": {"site": "CBT"}},
        },
        {"ai_models": []},
        target_market="mercadolibre",
        language="es-MX",
    )

    assert result["ok"] is False
    assert result["copy"] == {}
    retry_parts = [
        part
        for messages in seen["requests"]
        for message in messages
        for part in message.parts
        if isinstance(part, RetryPromptPart)
    ]
    assert retry_parts
    assert error_marker in str([part.content for part in retry_parts])
    assert len(seen["requests"]) == 3


@pytest.mark.parametrize(
    ("target_market", "product"),
    [
        (
            "mercadolibre",
            {
                "name": "Mexico organizer",
                "drafts": {
                    "mercadolibre": {
                        "site": "MLM",
                        "target_sites": [{"site": "MLM"}],
                    }
                },
            },
        ),
        (
            "ozon",
            {
                "name": "Ozon organizer",
                "drafts": {"mercadolibre": {"site": "CBT"}},
            },
        ),
    ],
    ids=("mercadolibre-non-cbt", "non-mercadolibre"),
)
def test_generate_copy_outside_mercadolibre_cbt_does_not_require_global_title(
    app_dir: Path,
    monkeypatch,
    target_market: str,
    product: dict[str, object],
) -> None:
    seen = _patch_structured_copy(
        monkeypatch,
        {
            "title": "Localized organizer",
            "description": "Localized organizer description.",
        },
    )

    result = copy_service.generate_copy(
        str(app_dir),
        product,
        {"ai_models": []},
        target_market=target_market,
        language="en-US",
    )

    assert result["ok"] is True
    assert "global_title" not in result["copy"]
    assert "global_title" not in seen["output_schema"]["properties"]
    user_prompt = next(
        message["content"]
        for message in seen["messages"]
        if message["role"] == "user"
    )
    assert "global_title" not in user_prompt


def test_configured_copy_prompt_contains_target_and_product_context(
    app_dir: Path,
) -> None:
    prompt = copy_service.build_copy_prompt_from_config(
        str(app_dir),
        {},
        {"name": "Manual organizer", "attributes": {"结构": "Foldable"}},
        "ozon",
        "ru-RU",
        "rewrite",
    )

    assert "ru-RU" in prompt["user"]
    assert "Ozon" in prompt["user"]
    assert "Manual organizer" in prompt["user"]
    assert "{$" not in prompt["user"]


def test_copy_generation_saves_first_valid_output_without_extra_model_request(
    app_dir: Path, monkeypatch,
) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload

    def unexpected_request(*_args, **_kwargs):
        pytest.fail("文案生成后不得额外调用模型。")

    monkeypatch.setattr(ai_gateway, "chat_structured", unexpected_request)
    context = get_context()
    product = context.products.save_product({
        "product_id": "copy-single-request", "name": "圣诞珍珠钻亚克力挂牌",
        "drafts": {"yandex": {"enabled": True, "title": "原始标题", "language": "ru-RU"}},
    })
    draft_id = product["drafts"]["yandex"]["draft_id"]
    generated = {
        "title": "Новогодняя подвеска",
        "description": "Жемчужные стразы создают объёмный эффект. Подойдёт для хобби взрослых и украшения ёлки.",
    }
    seen = _patch_structured_copy(monkeypatch, generated)

    response, status = generate_copy_payload({"draft_id": draft_id, "platform": "yandex"})

    assert status == 200
    assert response["ok"] is True
    assert len(seen["requests"]) == 1
    saved = context.products.load_draft_from_index(draft_id)["drafts"]["yandex"]
    assert saved["title"] == generated["title"]
    assert saved["description"] == generated["description"]
    assert saved["copy_source"] == "ai"


def test_copy_schema_errors_use_native_retry(app_dir: Path, monkeypatch) -> None:
    corrected = {"title": "Название", "description": "Описание товара."}

    def writer(messages, _info):
        has_feedback = any(
            isinstance(part, RetryPromptPart)
            for message in messages for part in message.parts
        )
        return corrected if has_feedback else {"title": "Название"}

    seen = _patch_structured_copy(monkeypatch, corrected, writer=writer)
    result = copy_service.generate_copy(
        str(app_dir), {"name": "挂牌"}, {}, target_market="yandex", language="ru-RU",
    )

    assert result["ok"] is True
    assert result["copy"]["description"] == corrected["description"]
    assert len(seen["requests"]) == 2


@pytest.mark.parametrize("payload", [
    {"title": "Название", "description": ""},
    {"title": "x" * 121, "description": "Описание товара."},
    {"title": "Название", "description": "Описание товара.", "alt_titles": ["я" * 121]},
])
def test_invalid_copy_is_not_saved(app_dir: Path, monkeypatch, payload) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload

    context = get_context()
    product = context.products.save_product({
        "product_id": "copy-invalid", "name": "挂牌",
        "drafts": {"yandex": {"enabled": True, "title": "原始标题", "language": "ru-RU"}},
    })
    draft_id = product["drafts"]["yandex"]["draft_id"]
    before = context.db.load_product_model("copy-invalid")
    _patch_structured_copy(monkeypatch, payload)

    response, status = generate_copy_payload({"draft_id": draft_id, "platform": "yandex"})

    assert status == 400
    assert response["ok"] is False
    assert context.db.load_product_model("copy-invalid") == before


def test_configured_copy_prompt_does_not_duplicate_output_schema(
    app_dir: Path,
) -> None:
    cbt_prompt = copy_service.build_copy_prompt_from_config(
        str(app_dir),
        {},
        {
            "name": "Manual organizer",
            "drafts": {"mercadolibre": {"site": "CBT"}},
        },
        "mercadolibre",
        "es-MX",
        "rewrite",
    )

    assert "global_title" not in cbt_prompt["user"]
    assert not any(
        field_declaration in cbt_prompt["user"]
        for field_declaration in (
            "title: string",
            "description: string",
            "bullets: array",
            "alt_titles: array",
            "search_keywords: array",
        )
    )


def test_api_chat_uses_pydantic_direct_boundary(tmp_path: Path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_direct_chat(**kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(
        ai_gateway_providers.ai_direct_request_service,
        "chat_json",
        fake_direct_chat,
    )

    result = ai_gateway.chat_json(
        tmp_path,
        {"ai_models": [_api_model()]},
        "copy.generate",
        [{"role": "user", "content": "Return JSON."}],
        temperature=0.35,
        max_tokens=128,
        stream=False,
    )

    assert result == {"ok": True}
    assert seen["use_case_id"] == "copy.generate"
    assert seen["temperature"] == 0.35
    assert seen["max_tokens"] == 128
    assert seen["required_capabilities"] == ("chat", "json")
    assert all(
        provider.provider_id != "pydantic_direct"
        for provider in ai_gateway.AI_PROVIDER_REGISTRY
    )


def test_api_chat_rejects_business_extra_body(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        ai_gateway_providers.ai_direct_request_service,
        "chat_json",
        lambda **kwargs: pytest.fail("非法 extra_body 不应到达 Pydantic 请求"),
    )

    with pytest.raises(ValueError, match="不允许业务层传入 extra_body"):
        ai_gateway.chat_json(
            tmp_path,
            {"ai_models": [_api_model()]},
            "copy.generate",
            [{"role": "user", "content": "Return JSON."}],
            extra_body={"tools": []},
            stream=False,
        )


def test_api_models_never_enter_external_provider_registry() -> None:
    normalized = ai_model_config.normalize_ai_model(_api_model())
    with pytest.raises(RuntimeError, match="Pydantic Direct Model"):
        ai_gateway._provider_for_model(normalized)
    assert {
        type(provider) for provider in ai_gateway.AI_PROVIDER_REGISTRY
    } == {ai_gateway.CodexCliProvider, ai_gateway.BrowserAiProvider, GeminiCanvasProvider}
    assert all(not provider.supports(normalized, "image_edit") for provider in ai_gateway.AI_PROVIDER_REGISTRY)


def test_codex_cli_chat_json_uses_local_command(tmp_path: Path, monkeypatch) -> None:
    from erp_web.services import ai_gateway_cli_provider as provider
    calls = []
    def call(operation, params, **kwargs):
        calls.append((operation, params))
        return {'text': '{"ok":true,"title":"Codex OK"}'}
    monkeypatch.setattr(provider, 'call_desktop', call)
    result = ai_gateway.chat_json(
        tmp_path,
        {
            "ai_models": [
                {
                    "id": "codex_cli_text",
                    "connection_type": "cli",
                    "provider": "Codex CLI",
                    "cli_tool": "codex",
                    "command": "codex",
                    "model": "gpt-5-codex",
                    "capabilities": ["chat", "json"],
                }
            ]
        },
        "copy.generate",
        [{"role": "user", "content": "Return title."}],
        stream=False,
    )

    assert result == {"ok": True, "title": "Codex OK"}
    assert calls[0][0] == "cli.run"
    assert "最终输出必须是一个合法 JSON 对象" in calls[0][1]["prompt"]


def test_browser_ai_provider_uses_browser_runtime(tmp_path: Path, monkeypatch) -> None:
    prompts: list[str] = []

    def fake_run_chat(app_dir, model, prompt, timeout=180):
        prompts.append(prompt)
        return browser_ai_runtime.BrowserAiRunResult(
            text='{"ok":true,"title":"Browser OK"}',
            image_urls=[],
            provider="chatgpt",
            browser_url="https://chatgpt.com/",
            profile_dir=str(tmp_path / "browser_profile"),
            port=9333,
            ready=True,
        )

    monkeypatch.setattr(
        ai_gateway.browser_ai_runtime,
        "run_browser_ai_chat",
        fake_run_chat,
    )
    browser_model = {
        "id": "browser_text",
        "connection_type": "browser",
        "provider": "Browser AI",
        "browser_provider": "chatgpt",
        "capabilities": ["chat", "json"],
        "enabled": True,
    }
    result = ai_gateway.chat_json(
        tmp_path,
        {"ai_models": [browser_model]},
        "copy.generate",
        [{"role": "user", "content": "Return title."}],
        stream=False,
    )

    assert result == {"ok": True, "title": "Browser OK"}
    assert "最终输出必须是一个合法 JSON 对象" in prompts[0]


def test_assign_upc_writes_current_product_and_returns_full_payload(
    tmp_path: Path,
) -> None:
    with temp_app_context(tmp_path):
        (tmp_path / "upc_pool.json").write_text(
            '{"values":["725272000007"],"used":[]}',
            encoding="utf-8",
        )
        saved = get_context().products.save_product(
            {
                "name": "UPC test product",
                "sku_items": [{"id": "single", "name": "默认规格", "active": True, "barcode": ""}],
                # 只有具备真实业务内容的草稿才会持久化；默认草稿模板不是
                # 独立平台事实，不能用商品主档 UPC 隐式回填。
                "drafts": {
                    "mercadolibre": {
                        "enabled": True,
                        "title": "UPC test Mercado Libre draft",
                    }
                },
            }
        )

        from erp_web.facades.product_facade import assign_upc
        result, status = assign_upc({"product_id": saved["product_id"]})
        assert status == 200

        assert result["ok"] is True
        assert result["assignments"] == [{"sku_id": "single", "upc": "725272000007"}]
        assert result["product"]["sku_items"][0]["barcode"] == "725272000007"
        assert "upc" not in result["product"]["drafts"]["mercadolibre"]
        assert isinstance(result["productsIndex"], list)


def test_product_summary_and_copy_prompt_exclude_unselected_and_inactive_draft_skus(
    app_dir: Path,
) -> None:
    product = {
        "name": "便携保温杯",
        "sku_items": [
            {"id": "s1", "name": "樱花粉 500ml", "options": {"颜色": "樱花粉"}, "active": True},
            {"id": "s2", "name": "曜石黑 750ml", "options": {"颜色": "曜石黑"}, "active": True},
            {"id": "s3", "name": "停用金色款", "options": {"颜色": "金色"}, "active": False},
        ],
        "drafts": {
            "ozon": {
                "draft_id": "draft-ozon-1",
                "platform": "ozon",
                "sku_items": [
                    {"sku_id": "s1", "selected": True},
                    {"sku_id": "s2", "selected": False},
                    {"sku_id": "s3", "selected": True},
                ],
            }
        },
    }

    summary = json.loads(copy_service.product_summary(product, target_market="ozon"))
    assert summary["SKU options"] == [{"sku_id": "s1", "name": "樱花粉 500ml", "options": {"颜色": "樱花粉"}}]

    prompt = copy_service.build_copy_prompt_from_config(
        str(app_dir),
        {},
        product,
        "ozon",
        "ru-RU",
        "rewrite",
    )
    assert "樱花粉 500ml" in prompt["user"]
    assert "曜石黑 750ml" not in prompt["user"]
    assert "停用金色款" not in prompt["user"]

    # 全部 SKU 取消勾选时，不向文案模型泄露未选规格
    product["drafts"]["ozon"]["sku_items"][0]["selected"] = False
    empty_summary = json.loads(copy_service.product_summary(product, target_market="ozon"))
    assert "SKU options" not in empty_summary


def test_bundle_summary_isolates_manual_name_and_includes_platform_attributes(
    app_dir: Path,
) -> None:
    product = {
        "name": "厨房防潮储粮桶",
        "materials": ["PP"],
        "sku_items": [
            {"id": "s25", "name": "2.5L", "options": {"容量": "2.5L"}, "active": True},
            {"id": "s175", "name": "1.75L", "options": {"容量": "1.75L"}, "active": True},
            {
                "id": "b-bad-name",
                "name": "3.5L*3+1.75*3",
                "options": {"备注": "误填3.5L"},
                "active": True,
                "bundle_components": [
                    {"sku_id": "s25", "quantity": 3},
                    {"sku_id": "s175", "quantity": 3},
                ],
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "d-ydx-1",
                "platform": "yandex",
                "attributes": {
                    "200": "旧合卡组名不应透传",
                    "14805580": {"values": [{"dictionary_value_id": "1", "value": "с крышкой"}]},
                },
                "sku_items": [
                    {
                        "sku_id": "b-bad-name",
                        "selected": True,
                        "attributes_by_target": {
                            "yandex:global": {
                                "200": "旧合卡组名",
                                "14805583": {"value": "6", "unit": "шт"},
                                "14871214": {"values": [{"dictionary_value_id": "2", "value": "прозрачный"}]},
                            }
                        },
                    }
                ],
            }
        },
    }
    labels = {
        "200": "Название группы",
        "14805580": "Особенности",
        "14805583": "Количество в упаковке",
        "14871214": "Цвет",
    }
    summary_text = copy_service.product_summary(
        product,
        target_market="yandex",
        attribute_labels=labels,
    )
    assert "3.5L*3+1.75*3" not in summary_text
    assert "误填3.5L" not in summary_text
    assert "旧合卡组名" not in summary_text
    parsed = json.loads(summary_text)
    assert parsed["Draft platform attributes"] == {"Особенности": "с крышкой"}
    assert parsed["SKU options"] == [
        {
            "sku_id": "b-bad-name",
            "is_bundle": True,
            "total_units": 6,
            "bundle_items": [
                {"name": "2.5L", "options": {"容量": "2.5L"}, "quantity": 3},
                {"name": "1.75L", "options": {"容量": "1.75L"}, "quantity": 3},
            ],
            "platform_attributes": {
                "Количество в упаковке": "6 шт",
                "Цвет": "прозрачный",
            },
        }
    ]

    prompt = copy_service.build_copy_prompt_from_config(
        str(app_dir),
        {},
        product,
        "yandex",
        "ru-RU",
        "rewrite",
        attribute_labels=labels,
    )
    assert "3.5L*3+1.75*3" not in prompt["user"]


def test_copy_generation_persists_warnings_and_yandex_per_sku_titles(
    app_dir: Path,
    monkeypatch,
) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload
    from erp_web.runtime_units.copy_generation import batch_generate_copy_for_products
    from erp_web.runtime_units.product_write_capabilities import _ai_draft_read_view

    context = get_context()
    saved = context.products.save_product(
        {
            "product_id": "prod-grain-1",
            "name": "防潮储粮桶",
            "materials": ["PP"],
            "sku_items": [
                {"id": "s25", "name": "2.5L", "options": {"容量": "2.5L"}, "active": True},
                {"id": "s175", "name": "1.75L", "options": {"容量": "1.75L"}, "active": True},
                {
                    "id": "b2",
                    "name": "2.5L+1.75L",
                    "active": True,
                    "bundle_components": [{"sku_id": "s25", "quantity": 1}, {"sku_id": "s175", "quantity": 1}],
                },
                {
                    "id": "b6",
                    "name": "3.5L*3+1.75*3",
                    "active": True,
                    "bundle_components": [{"sku_id": "s25", "quantity": 3}, {"sku_id": "s175", "quantity": 3}],
                },
            ],
            "drafts": {
                "yandex": {
                    "draft_id": "draft-grain-ydx",
                    "platform": "yandex",
                    "site": "global",
                    "language": "ru-RU",
                    "sku_items": [
                        {"sku_id": "s25", "selected": False, "sku": "S25"},
                        {"sku_id": "s175", "selected": False, "sku": "S175"},
                        {"sku_id": "b2", "selected": True, "sku": "B2"},
                        {"sku_id": "b6", "selected": True, "sku": "B6"},
                    ],
                },
                "mercadolibre": {
                    "draft_id": "draft-grain-ml",
                    "platform": "mercadolibre",
                    "site": "CBT",
                    "language": "es-MX",
                    "sku_items": [
                        {"sku_id": "b2", "selected": True, "sku": "MLB2"},
                        {"sku_id": "b6", "selected": True, "sku": "MLB6"},
                    ],
                },
            },
        }
    )

    seen_ydx = _patch_structured_copy(
        monkeypatch,
        {
            "title": "Набор контейнеров для сыпучих продуктов и круп, пластиковые, 1,75 л и 2,5 л",
            "description": "Контейнеры для сыпучих продуктов из пищевого полипропилена (PP).",
            "warnings": ["源标题提到带量杯，但包装清单未列出量杯，请运营核对实物。"],
            "sku_titles": [
                {
                    "sku_id": "b2",
                    "title": "Набор контейнеров для сыпучих продуктов и круп, пластиковые, 2,5 л и 1,75 л, 2 шт.",
                },
                {
                    "sku_id": "b6",
                    "title": "Набор контейнеров для сыпучих продуктов и круп, пластиковые, 2,5 л и 1,75 л, 6 шт.",
                },
            ],
        },
    )

    resp, status = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-grain-ydx", "platform": "yandex"}
    )
    assert status == 200
    assert resp["ok"] is True
    assert "sku_titles" in seen_ydx["output_schema"]["properties"]
    assert "3.5L*3+1.75*3" not in seen_ydx["messages"][0]["content"]

    draft = resp["draft"]
    assert draft["copy_warnings"] == ["源标题提到带量杯，但包装清单未列出量杯，请运营核对实物。"]
    sku_titles_by_id = {row["sku_id"]: row.get("title", "") for row in draft["sku_items"]}
    assert sku_titles_by_id["b2"].endswith("2 шт.")
    assert sku_titles_by_id["b6"].endswith("6 шт.")
    assert sku_titles_by_id["s25"] == ""

    # draft_read 视图同时暴露 copy_warnings 与各 SKU 独立标题
    read_view = _ai_draft_read_view(draft)
    assert read_view.copy_warnings == ("源标题提到带量杯，但包装清单未列出量杯，请运营核对实物。",)
    assert {item["sku_id"]: item["title"] for item in read_view.sku_items}["b6"].endswith("6 шт.")

    # 批量文案回执同步透出 copy_warnings 与 sku_title_count
    batch = batch_generate_copy_for_products(
        draft_ids=["draft-grain-ydx"],
        platform="yandex",
        include_products=False,
        include_index=False,
    )
    assert batch["ok"] is True
    assert batch["items"][0]["sku_title_count"] == 2
    assert batch["items"][0]["copy_warnings"] == ["源标题提到带量杯，但包装清单未列出量杯，请运营核对实物。"]
    assert "量杯" in batch["items"][0]["warning"]

    # 重新生成若不再含 sku_titles（如仅勾选单个 SKU），应清空旧 SKU 标题并清空已消除的告警
    _patch_structured_copy(
        monkeypatch,
        {
            "title": "Набор контейнеров для сыпучих продуктов, пластиковые, 2,5 л и 1,75 л, 2 шт.",
            "description": "Комплект из 2 пластиковых контейнеров.",
            "warnings": [],
        },
    )
    draft = context.db.load_draft_model("draft-grain-ydx")
    for row in draft["sku_items"]:
        if row["sku_id"] == "b6":
            row["selected"] = False
    _, save_err, save_status = context.products.save_draft_content(draft)
    assert save_err is None and save_status == 200
    resp_single, status_single = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-grain-ydx", "platform": "yandex"}
    )
    assert status_single == 200
    assert resp_single["draft"]["copy_warnings"] == []
    by_id_after = {row["sku_id"]: row.get("title", "") for row in resp_single["draft"]["sku_items"]}
    assert by_id_after["b2"] == ""

    # Mercado Libre 不启用 sku_titles 字段
    seen_ml = _patch_structured_copy(
        monkeypatch,
        {
            "title": "Contenedores de granos de plástico",
            "global_title": "Plastic grain storage containers",
            "description": "Juego de contenedores herméticos para granos y harina.",
        },
    )
    ml_resp, ml_status = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-grain-ml", "platform": "mercadolibre"}
    )
    assert ml_status == 200
    assert "sku_titles" not in seen_ml["output_schema"]["properties"]
    assert ml_resp["draft"]["copy_warnings"] == []


def test_generate_copy_rejects_overlong_sku_title(
    app_dir: Path,
    monkeypatch,
) -> None:
    product = {
        "name": "储粮桶",
        "sku_items": [
            {"id": "s1", "name": "1.75L", "active": True},
            {"id": "s2", "name": "2.5L", "active": True},
        ],
        "drafts": {
            "yandex": {
                "draft_id": "d-overlong",
                "platform": "yandex",
                "sku_items": [
                    {"sku_id": "s1", "selected": True},
                    {"sku_id": "s2", "selected": True},
                ],
            }
        },
    }
    seen = _patch_structured_copy(
        monkeypatch,
        {
            "title": "Набор контейнеров для сыпучих продуктов",
            "description": "Описание контейнеров.",
            "sku_titles": [
                {"sku_id": "s1", "title": "я" * 121},
                {"sku_id": "s2", "title": "Контейнер 2,5 л"},
            ],
        },
    )
    result = copy_service.generate_copy(
        str(app_dir),
        product,
        {"ai_models": []},
        target_market="yandex",
        language="ru-RU",
    )
    assert result["ok"] is False
    assert len(seen["requests"]) == 3
    feedback = [
        part.content
        for message in seen["requests"][-1]
        for part in message.parts
        if isinstance(part, RetryPromptPart)
    ]
    assert "120" in str(feedback)


def test_copy_prompt_and_schema_require_front_loaded_bundle_unit_count(
    app_dir: Path,
) -> None:
    from erp_web.schemas.copy import localized_copy_output_type

    product = {
        "name": "防潮储粮桶",
        "sku_items": [
            {"id": "s25", "name": "2.5L", "options": {"容量": "2.5L"}, "active": True},
            {
                "id": "b5",
                "name": "2.5L*5",
                "active": True,
                "bundle_components": [{"sku_id": "s25", "quantity": 5}],
            },
        ],
        "drafts": {
            "yandex": {
                "draft_id": "draft-single-bundle",
                "platform": "yandex",
                "sku_items": [
                    {"sku_id": "s25", "selected": False},
                    {"sku_id": "b5", "selected": True},
                ],
            }
        },
    }
    prompt = copy_service.build_copy_prompt_from_config(
        str(app_dir),
        {},
        product,
        "yandex",
        "ru-RU",
        "rewrite",
    )
    assert '"SKU selection mix": "bundle_only"' in prompt["user"]
    assert '"total_units": 5' in prompt["user"]
    assert "套装标题件数强调与前置" in prompt["user"]
    assert "前 50–60 字符" in prompt["user"]
    assert "全部所选组合 SKU 的 total_units 相同" in prompt["user"]

    schema = localized_copy_output_type(120, include_sku_titles=True).model_json_schema()
    sku_title_schema = next(
        defn for name, defn in schema.get("$defs", {}).items() if name.startswith("SkuLocalizedTitle")
    )
    assert "前 50–60 字符" in sku_title_schema["properties"]["title"]["description"]


@pytest.mark.parametrize(
    "bad_sku_titles",
    [
        None,
        [],
        [{"sku_id": "s1", "title": "Контейнер 1,75 л"}],
        [
            {"sku_id": "s1", "title": "Контейнер 1,75 л"},
            {"sku_id": "s1", "title": "Контейнер 1,75 л повтор"},
        ],
        [
            {"sku_id": "s1", "title": "Контейнер 1,75 л"},
            {"sku_id": "s2", "title": "Контейнер 2,5 л"},
            {"sku_id": "unknown-sku", "title": "Неизвестный SKU"},
        ],
        [
            {"sku_id": "s1", "title": "Контейнер 1,75 л"},
            {"sku_id": "s2", "title": "   "},
        ],
    ],
    ids=("omitted", "empty", "partial", "duplicate", "unknown", "blank-title"),
)
def test_multi_sku_copy_rejects_invalid_sku_titles_without_clearing_existing(
    app_dir: Path,
    monkeypatch,
    bad_sku_titles,
) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload
    from erp_web.product_model.merge_model import apply_copy_payload_to_draft

    context = get_context()
    saved = context.products.save_product(
        {
            "product_id": "prod-strict-sku-titles",
            "name": "储粮桶",
            "sku_items": [
                {"id": "s1", "name": "1.75L", "options": {"容量": "1.75L"}, "active": True},
                {"id": "s2", "name": "2.5L", "options": {"容量": "2.5L"}, "active": True},
            ],
            "drafts": {
                "yandex": {
                    "draft_id": "draft-strict-sku-titles",
                    "platform": "yandex",
                    "site": "global",
                    "language": "ru-RU",
                    "title": "Старый заголовок",
                    "description": "Старое описание",
                    "sku_items": [
                        {"sku_id": "s1", "selected": True, "sku": "S1", "title": "Исходный заголовок S1"},
                        {"sku_id": "s2", "selected": True, "sku": "S2", "title": "Исходный заголовок S2"},
                    ],
                }
            },
        }
    )

    payload: dict[str, object] = {
        "title": "Набор контейнеров для сыпучих продуктов",
        "description": "Описание контейнеров.",
    }
    if bad_sku_titles is not None:
        payload["sku_titles"] = bad_sku_titles
    _patch_structured_copy(monkeypatch, payload)

    resp, status = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-strict-sku-titles", "platform": "yandex"}
    )
    assert status == 400
    assert resp["ok"] is False

    # 数据库中已有 sku_title 与 copy_basis 保持原样，未被清空或误盖章。
    after = context.db.load_draft_model("draft-strict-sku-titles")
    assert after["title"] == "Старый заголовок"
    assert after.get("copy_basis") == {}
    assert {r["sku_id"]: r.get("title") for r in after["sku_items"]} == {
        "s1": "Исходный заголовок S1",
        "s2": "Исходный заголовок S2",
    }

    # merge_model 层同样拒绝不完整/非法 sku_titles，不破坏草稿原内容。
    draft_copy = context.db.load_draft_model("draft-strict-sku-titles")
    with pytest.raises(ValueError):
        apply_copy_payload_to_draft(
            draft_copy,
            "yandex",
            dict(payload),
            product=saved,
        )
    assert {r["sku_id"]: r.get("title") for r in draft_copy["sku_items"]} == {
        "s1": "Исходный заголовок S1",
        "s2": "Исходный заголовок S2",
    }


def test_copy_save_rejects_mid_generation_sku_drift_but_allows_price_and_stock_edits(
    app_dir: Path,
    monkeypatch,
) -> None:
    from erp_web.facades.copy_facade import generate_copy_payload

    context = get_context()
    saved = context.products.save_product(
        {
            "product_id": "prod-drift-check",
            "name": "密封罐",
            "sku_items": [
                {"id": "s1", "name": "500ml", "options": {"容量": "500ml"}, "active": True},
                {"id": "s2", "name": "1000ml", "options": {"容量": "1000ml"}, "active": True},
            ],
            "drafts": {
                "yandex": {
                    "draft_id": "draft-drift-check",
                    "platform": "yandex",
                    "site": "global",
                    "language": "ru-RU",
                    "title": "Исходный заголовок",
                    "description": "Исходное описание",
                    "sku_items": [
                        {"sku_id": "s1", "selected": True, "sku": "S1", "stock": "10"},
                        {"sku_id": "s2", "selected": False, "sku": "S2", "stock": "10"},
                    ],
                }
            },
        }
    )

    # 1. 模型生成期间用户仅修改库存（无关文案事实）-> 允许安全合并
    def writer_stock_edit(_messages, _info):
        cur = context.db.load_draft_model("draft-drift-check")
        cur["sku_items"][0]["stock"] = "99"
        context.products.save_draft_content(cur)
        return {
            "title": "Банка для хранения 500 мл",
            "description": "Герметичная банка объёмом 500 мл.",
        }

    _patch_structured_copy(monkeypatch, {}, writer=writer_stock_edit)
    resp_ok, status_ok = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-drift-check", "platform": "yandex"}
    )
    assert status_ok == 200 and resp_ok["ok"] is True
    after_ok = context.db.load_draft_model("draft-drift-check")
    assert after_ok["title"] == "Банка для хранения 500 мл"
    assert after_ok["sku_items"][0]["stock"] == "99"
    assert list(after_ok["copy_basis"]["sku_facts"].keys()) == ["s1"]

    # 2. 模型生成期间用户扩选 s2 -> 落盘前校验事实漂移，拒绝旧结果覆盖
    def writer_sku_expand(_messages, _info):
        cur = context.db.load_draft_model("draft-drift-check")
        cur["sku_items"][1]["selected"] = True
        context.products.save_draft_content(cur)
        return {
            "title": "Устаревший заголовок только для 500 мл",
            "description": "Устаревшее описание.",
        }

    _patch_structured_copy(monkeypatch, {}, writer=writer_sku_expand)
    resp_drift, status_drift = generate_copy_payload(
        {"product_id": saved["product_id"], "draft_id": "draft-drift-check", "platform": "yandex"}
    )
    assert status_drift == 409
    assert resp_drift["ok"] is False
    assert resp_drift["error_code"] == "COPY_FACTS_DRIFTED"
    after_drift = context.db.load_draft_model("draft-drift-check")
    assert after_drift["title"] == "Банка для хранения 500 мл"
    # copy_basis 仍保持旧的 ["s1"]，未误把新扩选的 s2 标为已覆盖
    assert list(after_drift["copy_basis"]["sku_facts"].keys()) == ["s1"]
