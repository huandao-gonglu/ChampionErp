from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import inspect
import json
from dataclasses import replace
from pathlib import Path

import pytest
import httpx
from openai import AsyncOpenAI
from openai.types.responses.response import Response
from pydantic import BaseModel, ConfigDict, TypeAdapter
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import (
    BinaryContent,
    FilePart,
    ModelRequest,
    ModelResponse,
    PartStartEvent,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters, OutputObjectDefinition
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.function import DeltaThinkingPart, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.native_tools import ImageGenerationTool
from pydantic_ai.providers import Provider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.profiles import ModelProfile

from erp_web.context import get_context
from erp_web.services import ai_direct_request_service, ai_model_probe_service
from erp_web.services.ai_model_factory import PydanticModelBinding
from erp_web.services.ai_model_errors import (
    AIHTTPError,
    AIModelRequestError,
    map_pydantic_model_error,
)
from erp_web.services.ai_pydantic_image_model import OpenAIImagesModel


def _binding(
    *,
    output: str = '{"ok":true}',
    required: tuple[str, ...] = ("chat", "json"),
) -> PydanticModelBinding:
    return PydanticModelBinding(
        model=TestModel(custom_output_text=output),
        model_settings={},
        model_id="test-model",
        model_name="test-model",
        provider_id="openai",
        provider_family="openai",
        api_style="openai_compatible",
        model_config={
            "id": "test-model",
            "provider_id": "openai",
            "provider": "Test",
            "base_url": "https://api.example.com/v1",
        },
        required_capabilities=required,
    )


class _LocalizedCopyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    global_title: str


class _ProbeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool


def _call_structured(
    tmp_path: Path,
    monkeypatch,
    *,
    output: str,
) -> tuple[_LocalizedCopyOutput, dict[str, object]]:
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda *args, **kwargs: _binding(),
    )

    def fake_request(**kwargs):
        captured.update(kwargs)
        return ModelResponse(parts=[TextPart(output)])

    monkeypatch.setattr(ai_direct_request_service, "_request", fake_request)
    result = ai_direct_request_service.chat_structured(
        app_dir=tmp_path,
        use_case_id="copy.generate",
        model={"id": "test-model"},
        required_capabilities=("chat", "json"),
        messages=[{"role": "user", "content": "生成本地化标题。"}],
        generation_settings={"temperature": 0},
        temperature=0.7,
        max_tokens=64,
        timeout_seconds=30,
        stream=False,
        output_type=_LocalizedCopyOutput,
    )
    return result, captured


def test_direct_chat_structured_sends_schema_and_returns_validated_model(
    tmp_path: Path,
    monkeypatch,
) -> None:
    result, captured = _call_structured(
        tmp_path,
        monkeypatch,
        output=(
            '{"title":"本地化标题","global_title":"Global English Title"}'
        ),
    )

    assert result == _LocalizedCopyOutput(
        title="本地化标题",
        global_title="Global English Title",
    )
    assert isinstance(result, _LocalizedCopyOutput)
    parameters = captured["parameters"]
    assert isinstance(parameters, ModelRequestParameters)
    assert parameters.output_mode == "prompted"
    assert parameters.output_object is not None
    assert parameters.output_object.json_schema == TypeAdapter(
        _LocalizedCopyOutput
    ).json_schema()
    assert "response_format" not in inspect.signature(
        ai_direct_request_service.chat_structured
    ).parameters


@pytest.mark.parametrize(
    ("output", "invalid_field"),
    [
        ('{"title":"本地化标题"}', "global_title"),
        (
            '{"title":"本地化标题","global_title":"Global Title",'
            '"unexpected":"not allowed"}',
            "unexpected",
        ),
    ],
)
def test_direct_chat_structured_rejects_invalid_model_output(
    tmp_path: Path,
    monkeypatch,
    output: str,
    invalid_field: str,
) -> None:
    with pytest.raises((RuntimeError, ValueError), match=invalid_field):
        _call_structured(tmp_path, monkeypatch, output=output)


def test_direct_chat_json_uses_pydantic_model_request(
    tmp_path: Path,
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_factory(model, **kwargs):
        captured.update(kwargs)
        return _binding()

    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        fake_factory,
    )
    result = ai_direct_request_service.chat_json(
        app_dir=tmp_path,
        use_case_id="copy.generate",
        model={"id": "test-model"},
        required_capabilities=("chat", "json"),
        messages=[
            {"role": "system", "content": "Return JSON."},
            {"role": "user", "content": "Return ok."},
        ],
        generation_settings={"temperature": 0},
        temperature=0.7,
        max_tokens=64,
        timeout_seconds=30,
        response_format=True,
        stream=False,
    )

    assert result == {"ok": True}
    assert captured["generation_settings"] == {
        "temperature": 0,
        "max_output_tokens": 64,
    }
    assert captured["required_capabilities"] == ("chat", "json")


def test_direct_stream_emits_pydantic_text_events(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda *args, **kwargs: _binding(output='{"streamed":true}'),
    )
    deltas: list[str] = []

    result = ai_direct_request_service.chat_json(
        app_dir=tmp_path,
        use_case_id="copy.generate",
        model={"id": "test-model"},
        required_capabilities=("chat", "json"),
        messages=[{"role": "user", "content": "Return JSON."}],
        generation_settings=None,
        temperature=0,
        max_tokens=None,
        timeout_seconds=30,
        response_format=True,
        stream=True,
        token_callback=deltas.append,
    )

    assert result == {"streamed": True}
    assert "".join(deltas) == '{"streamed":true}'


def test_direct_stream_only_exposes_text_through_the_token_callback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    async def stream_response(messages, agent_info):
        del messages, agent_info
        yield {0: DeltaThinkingPart(content="先分析属性")}
        yield {0: DeltaThinkingPart(content="，再生成结果")}
        yield '{"streamed":true}'

    binding = replace(
        _binding(output='{"streamed":true}'),
        model=FunctionModel(stream_function=stream_response),
    )
    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda *args, **kwargs: binding,
    )
    text_deltas: list[str] = []

    result = ai_direct_request_service.chat_json(
        app_dir=tmp_path,
        use_case_id="text.translate",
        model={"id": "test-model"},
        required_capabilities=("chat", "json"),
        messages=[{"role": "user", "content": "Return JSON."}],
        generation_settings=None,
        temperature=0,
        max_tokens=None,
        timeout_seconds=30,
        response_format=True,
        stream=True,
        token_callback=text_deltas.append,
    )

    assert result == {"streamed": True}
    assert text_deltas == ['{"streamed":true}']


def test_responses_json_direct_request_passes_system_prompt_as_instructions(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return Response.model_validate(
                {
                    "id": "resp_test",
                    "created_at": 0,
                    "model": "qwen3.7-plus",
                    "object": "response",
                    "output": [
                        {
                            "id": "msg_test",
                            "type": "message",
                            "status": "completed",
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": '{"probe_token":"nonce","ok":true}',
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                    "parallel_tool_calls": False,
                    "tool_choice": "auto",
                    "tools": [],
                    "status": "completed",
                }
            )

    class Client:
        base_url = "https://api.example.com/v1"
        responses = Responses()

    class FakeProvider(Provider[object]):
        _client = Client()

        @property
        def name(self) -> str:
            return "openai"

        @property
        def base_url(self) -> str:
            return "https://api.example.com/v1"

        @property
        def client(self) -> object:
            return self._client

    binding = replace(
        _binding(),
        model=OpenAIResponsesModel(
            "qwen3.7-plus",
            provider=FakeProvider(),
            profile=ModelProfile(supports_json_object_output=True),
        ),
        api_style="openai_responses",
    )

    result, request_mode = ai_direct_request_service.request_json_for_probe(
        app_dir=tmp_path,
        binding=binding,
        messages=[
            {"role": "system", "content": "只返回合法 JSON。"},
            {"role": "user", "content": "返回探测结果 JSON。"},
        ],
    )

    assert result == {"probe_token": "nonce", "ok": True}
    assert request_mode == ""
    assert calls[0]["input"] == [
        {"role": "system", "content": "只返回合法 JSON。"},
        {"role": "user", "content": "返回探测结果 JSON。"},
    ]
    assert calls[0]["text"] == {"format": {"type": "json_object"}}


def test_probe_direct_request_returns_native_text_and_function_call_parts(
    tmp_path: Path,
    monkeypatch,
) -> None:
    response = ModelResponse(
        parts=[
            TextPart("provider-text"),
            ToolCallPart(
                tool_name="noop",
                args={"probe_token": "nonce"},
                tool_call_id="call-1",
            ),
        ]
    )
    monkeypatch.setattr(
        ai_direct_request_service,
        "_request",
        lambda **kwargs: response,
    )
    actual = ai_direct_request_service.request_for_probe(
        app_dir=tmp_path,
        binding=_binding(required=("tool_calling",)),
        messages=[{"role": "user", "content": "call noop"}],
    )

    assert actual is response
    assert actual.text == "provider-text"
    assert isinstance(actual.parts[1], ToolCallPart)


def test_probe_json_uses_pydantic_output_schema_and_validation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    captured: dict[str, object] = {}

    def request_for_probe(**kwargs):
        captured.update(kwargs)
        return ModelResponse(parts=[TextPart('{"ok": true}')])

    monkeypatch.setattr(
        ai_direct_request_service,
        "request_for_probe",
        request_for_probe,
    )

    result, request_mode = ai_direct_request_service.request_json_for_probe(
        app_dir=tmp_path,
        binding=_binding(),
        messages=[{"role": "user", "content": "返回 JSON。"}],
        output_type=_ProbeOutput,
    )

    output_object = captured["output_object"]
    assert isinstance(output_object, OutputObjectDefinition)
    assert result == {"ok": True}
    assert request_mode == ""
    assert captured["response_format"] is True
    assert output_object.json_schema["properties"]["ok"]["type"] == "boolean"


def test_probe_json_rejects_plain_text_with_localized_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        ai_direct_request_service,
        "request_for_probe",
        lambda **kwargs: ModelResponse(parts=[TextPart("I cannot browse the web.")]),
    )

    with pytest.raises(
        ai_direct_request_service.AiProbeStructuredOutputError,
        match="模型返回的内容不是 JSON object",
    ):
        ai_direct_request_service.request_json_for_probe(
            app_dir=tmp_path,
            binding=_binding(),
            messages=[{"role": "user", "content": "返回 JSON。"}],
            output_type=_ProbeOutput,
        )


def test_probe_recovers_responses_null_output_after_complete_stream(
    tmp_path: Path,
) -> None:
    # 通过公开 Provider 和模拟 HTTP 验证真实流解析，不再调用 Pydantic 私有辅助函数。
    wire_response = {
        "id": "response-test", "object": "response", "created_at": 0,
        "model": "test-model", "status": "in_progress", "output": [],
    }
    wire_events = [
        {"type": "response.created", "response": wire_response},
        {"type": "response.output_item.added", "output_index": 0, "item": {
            "type": "message", "id": "message-test", "role": "assistant", "content": [], "status": "in_progress",
        }},
        {"type": "response.output_text.delta", "item_id": "message-test", "output_index": 0, "content_index": 0, "delta": "Hello!"},
        {"type": "response.completed", "response": {**wire_response, "status": "completed", "output": None}},
    ]
    content = "".join(f"data: {json.dumps({**event, 'sequence_number': i})}\n\n" for i, event in enumerate(wire_events))
    client = AsyncOpenAI(api_key="isolated-test", http_client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)),
    ))
    binding = replace(
        _binding(output="Hello!", required=("chat",)),
        api_style="openai_responses",
        model=OpenAIResponsesModel("test-model", provider=OpenAIProvider(openai_client=client)),
    )

    actual = ai_direct_request_service._request(
        app_dir=tmp_path, use_case_id="config.ai_model_probe", binding=binding,
        messages=[ModelRequest(parts=[UserPromptPart("hello")])],
        parameters=ModelRequestParameters(), stream=True,
        emit_text_delta=None, emit_reasoning_delta=None,
    )
    assert actual.text == "Hello!"


def test_probe_does_not_hide_unrelated_none_iteration_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class UnrelatedFailureStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise TypeError("'NoneType' object is not iterable")

        def get(self) -> ModelResponse:
            return ModelResponse(parts=[TextPart("must not recover")])

    @asynccontextmanager
    async def fake_model_request_stream(*args, **kwargs):
        del args, kwargs
        yield UnrelatedFailureStream()

    monkeypatch.setattr(
        ai_direct_request_service.direct,
        "model_request_stream",
        fake_model_request_stream,
    )
    binding = replace(_binding(required=("chat",)), api_style="openai_responses")

    with pytest.raises(TypeError, match="NoneType"):
        ai_direct_request_service._request(
            app_dir=tmp_path,
            use_case_id="config.ai_model_probe",
            binding=binding,
            messages=[ModelRequest(parts=[UserPromptPart("hello")])],
            parameters=ModelRequestParameters(),
            stream=True,
            emit_text_delta=None,
            emit_reasoning_delta=None,
        )


def test_web_search_uses_the_verified_capability_profile_recipe() -> None:
    binding = replace(
        _binding(required=("web_search",)),
        model=TestModel(profile=ModelProfile(supported_native_tools=frozenset())),
    )
    binding.model_config["capability_profiles"] = {
        "web_search": {
            "version": 2,
            "tested": True,
            "request_mode": "enable_search",
        }
    }

    native_tools, settings = ai_direct_request_service._web_search_parameters(
        binding,
        binding.model_settings,
    )

    assert native_tools == []
    assert settings["extra_body"] == {
        "enable_search": True,
        "search_options": {"forced_search": True},
    }
    assert ai_direct_request_service.web_search_request_mode(binding) == "enable_search"


def test_image_response_is_normalized_from_pydantic_file_part() -> None:
    raw = b"\x89PNG\r\n\x1a\nimage"
    response = ModelResponse(
        parts=[
            FilePart(
                content=BinaryContent(data=raw, media_type="image/png")
            )
        ]
    )

    results = ai_direct_request_service._image_results(
        response,
        provider_name="Test",
        mode="edit",
        source_id="source-1",
    )

    assert results == [
        {
            "provider": "Test",
            "mode": "edit",
            "source_id": "source-1",
            "suffix": ".png",
            "b64_json": base64.b64encode(raw).decode("ascii"),
        }
    ]


def test_image_edit_failure_does_not_fallback_to_generation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "source.png"
    source.write_bytes(ai_model_probe_service._image_edit_probe_bytes())
    calls: list[str] = []

    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda *args, **kwargs: _binding(required=("image_edit",)),
    )

    def fail_request(**kwargs):
        calls.append(kwargs["action"])
        raise RuntimeError("edit failed")

    monkeypatch.setattr(ai_direct_request_service, "_image_request", fail_request)

    with pytest.raises(RuntimeError, match="edit failed"):
        ai_direct_request_service.edit_images(
            app_dir=tmp_path,
            use_case_id="image.translate",
            model={"id": "test-model"},
            required_capabilities=("image_edit",),
            prompt="translate",
            images=[{"id": "source-1", "path": str(source)}],
            size="1024x1024",
            quality="medium",
            count=1,
            timeout_seconds=30,
        )

    assert calls == ["edit"]


def test_openai_images_model_and_direct_edit_record_unified_trace(
    tmp_path: Path,
    monkeypatch,
) -> None:
    raw = ai_model_probe_service._image_edit_probe_bytes()
    source = tmp_path / "source.png"
    source.write_bytes(raw)

    class Images:
        async def edit(self, **kwargs):
            item = type(
                "ImageItem",
                (),
                {
                    "b64_json": base64.b64encode(raw).decode("ascii"),
                    "url": None,
                    "revised_prompt": "Clean white studio background with centered item.",
                },
            )()
            usage = type("Usage", (), {"input_tokens": 320, "output_tokens": 1024})()
            return type("ImageResponse", (), {"data": [item], "usage": usage})()

    class Client:
        images = Images()

    class FakeProvider(Provider[object]):
        _client = Client()

        @property
        def name(self) -> str:
            return "openai"

        @property
        def base_url(self) -> str:
            return "https://api.example.com/v1"

        @property
        def client(self) -> object:
            return self._client

    binding = _binding(required=("image_edit",))
    monkeypatch.setattr(
        ai_direct_request_service,
        "create_pydantic_model_binding",
        lambda *args, **kwargs: type(binding)(
            model=OpenAIImagesModel("gpt-image-1", provider=FakeProvider()),
            model_settings=binding.model_settings,
            model_id=binding.model_id,
            model_name="gpt-image-1",
            provider_id="openai",
            provider_family=binding.provider_family,
            api_style="openai_compatible",
            model_config={"id": "img-api", "provider": "OpenAI", "model": "gpt-image-1"},
            required_capabilities=("image_edit",),
        ),
    )

    results = ai_direct_request_service.edit_images(
        app_dir=tmp_path,
        use_case_id="image.translate",
        model={"id": "img-api"},
        required_capabilities=("image_edit",),
        prompt="clean white ecom",
        images=[{"id": "source-1", "path": str(source)}],
        size="1024x1024",
        quality="medium",
        count=1,
        timeout_seconds=30,
        aspect_ratio="1:1",
    )
    assert len(results) == 1
    trace = results[0]["trace"]
    assert trace["channel"] == "api:openai_compatible"
    assert trace["requested_model"] == "gpt-image-1"
    assert trace["actual_model_version"] == "gpt-image-1"
    assert trace["revised_prompt"] == "Clean white studio background with centered item."
    assert trace["usage"] == {"prompt_tokens": 320, "output_tokens": 1024, "total_tokens": 1344}
    assert trace["request_params"]["aspect_ratio"] == "1:1"
    assert trace["request_params"]["size"] == "1024x1024"
    assert trace["elapsed_ms"] >= 0


def test_focused_image_model_returns_pydantic_file_part() -> None:
    raw = ai_model_probe_service._image_edit_probe_bytes()
    calls: list[dict[str, object]] = []

    class Images:
        async def edit(self, **kwargs):
            calls.append(kwargs)
            item = type(
                "ImageItem",
                (),
                {"b64_json": base64.b64encode(raw).decode("ascii"), "url": None},
            )()
            return type("ImageResponse", (), {"data": [item]})()

    class Client:
        images = Images()

    class FakeProvider(Provider[object]):
        _client = Client()

        @property
        def name(self) -> str:
            return "test"

        @property
        def base_url(self) -> str:
            return "https://api.example.com/v1"

        @property
        def client(self) -> object:
            return self._client

    model = OpenAIImagesModel("gpt-image-test", provider=FakeProvider())
    response = asyncio.run(
        model.request(
            [
                ModelRequest(
                    parts=[
                        UserPromptPart(
                            [
                                "edit",
                                BinaryContent(data=raw, media_type="image/png"),
                            ]
                        )
                    ]
                )
            ],
            {},
            ModelRequestParameters(
                native_tools=[ImageGenerationTool(action="edit")],
                allow_text_output=False,
                allow_image_output=True,
            ),
        )
    )

    assert response.files == [BinaryContent(data=raw, media_type="image/png")]
    assert calls[0]["model"] == "gpt-image-test"
    assert calls[0]["image"][0] == "source-1.png"


def test_pydantic_http_error_is_stable_and_redacted() -> None:
    mapped = map_pydantic_model_error(
        ModelHTTPError(
            403,
            "test-model",
            {
                "error": {
                    "message": "Bearer secret-token sk-very-secret-key was rejected"
                }
            },
        ),
        model_id="model-1",
        model_name="test-model",
        api_style="openai_compatible",
        base_url="https://api.example.com/v1?token=secret",
    )

    assert isinstance(mapped, AIHTTPError)
    assert mapped.status_code == 403
    assert mapped.endpoint == "api.example.com/openai_compatible"
    assert "secret-token" not in str(mapped)
    assert "very-secret-key" not in str(mapped)


def test_pydantic_http_error_keeps_code_message_and_request_id() -> None:
    mapped = map_pydantic_model_error(
        ModelHTTPError(
            400,
            "test-model",
            {
                "error": {
                    "code": "invalid_tool_schema",
                    "message": "Tool schema is not supported.",
                },
                "request_id": "request-123",
            },
        ),
        model_id="model-1",
        model_name="test-model",
        api_style="openai_responses",
        base_url="https://api.example.com/v1",
    )

    assert isinstance(mapped, AIHTTPError)
    assert mapped.detail == (
        "code=invalid_tool_schema; message=Tool schema is not supported.; "
        "request_id=request-123"
    )


def test_pydantic_api_error_keeps_provider_message_and_only_redacts_secret() -> None:
    mapped = map_pydantic_model_error(
        ModelAPIError(
            "test-model",
            "Provider connection failed for sk-very-secret-provider-key",
        ),
        model_id="model-1",
        model_name="test-model",
        api_style="openai_responses",
        base_url="https://api.example.com/v1",
    )

    assert isinstance(mapped, AIModelRequestError)
    assert "Provider connection failed" in str(mapped)
    assert "very-secret-provider-key" not in str(mapped)


def test_chat_structured_omits_unsupported_temperature_for_reasoning_models_without_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import warnings
    from pydantic import BaseModel

    class SimpleIdentity(BaseModel):
        label: str

    captured_bindings: list[PydanticModelBinding] = []

    def fake_request(**kwargs):
        binding = kwargs["binding"]
        parameters = kwargs["parameters"]
        captured_bindings.append(binding)
        # 触发真实 Pydantic AI OpenAI prepare_request 校验，确认不发射 temperature 告警。
        binding.model.prepare_request(binding.model_settings, parameters)
        return ModelResponse(parts=[TextPart('{"label": "flute"}')])

    monkeypatch.setattr(ai_direct_request_service, "_request", fake_request)

    reasoning_model = {
        "id": "model-gpt6",
        "name": "GPT-6.2 Sol",
        "connection_type": "api",
        "provider_id": "openai",
        "api_style": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-test-key",
        "model": "gpt-6.2-sol",
        "capabilities": ["chat", "json"],
    }
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        parsed = ai_direct_request_service.chat_structured(
            app_dir=tmp_path,
            use_case_id="category.product_match",
            model=reasoning_model,
            required_capabilities=("chat", "json"),
            messages=[{"role": "user", "content": "identify"}],
            generation_settings=None,
            temperature=0.1,
            max_tokens=None,
            timeout_seconds=15,
            stream=False,
            output_type=SimpleIdentity,
        )

    assert parsed.label == "flute"
    assert "temperature" not in captured_bindings[0].model_settings
    assert not [
        w for w in caught if "Sampling parameters" in str(w.message)
    ]

    standard_model = {
        **reasoning_model,
        "id": "model-gpt4o",
        "name": "GPT-4o",
        "model": "gpt-4o",
    }
    parsed_standard = ai_direct_request_service.chat_structured(
        app_dir=tmp_path,
        use_case_id="category.product_match",
        model=standard_model,
        required_capabilities=("chat", "json"),
        messages=[{"role": "user", "content": "identify"}],
        generation_settings=None,
        temperature=0.1,
        max_tokens=None,
        timeout_seconds=15,
        stream=False,
        output_type=SimpleIdentity,
    )
    assert parsed_standard.label == "flute"
    assert captured_bindings[1].model_settings["temperature"] == 0.1


def test_image_to_text_deadline_cancels_the_whole_model_request(tmp_path, monkeypatch):
    cancelled = []

    async def waiting_for_provider(*args, **kwargs):
        try:
            await asyncio.sleep(5)
        finally:
            cancelled.append(True)

    monkeypatch.setattr(ai_direct_request_service, "create_pydantic_model_binding",
                        lambda *args, **kwargs: _binding(required=("chat", "image_understanding")))
    monkeypatch.setattr(ai_direct_request_service.direct, "model_request", waiting_for_provider)
    with pytest.raises(TimeoutError):
        ai_direct_request_service.image_to_text(
            app_dir=tmp_path, use_case_id="global.chat", model={},
            image=BinaryContent(data=b"photo", media_type="image/jpeg"),
            instructions="只读原图", prompt="查找包装标注", generation_settings=None, timeout_seconds=0.05,
        )
    assert cancelled == [True]
