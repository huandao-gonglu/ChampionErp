"""本机 API 经过真实模型工厂、SDK 与桌面队列，测试不访问模型服务。"""
import asyncio
import base64
import hashlib
import json

import httpx2
import pytest
from pydantic_ai import Agent

from erp_web.context import get_context
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import ai_model_config
from erp_web.services.ai_model_factory import create_pydantic_model_binding
from erp_web.services.config_service import merge_ai_config
from erp_web.services.desktop_connection_service import DesktopUnavailable, bind_desktop_connection
from tests.test_ai_model_factory import model_config


def desktop_model(**kwargs):
    return model_config(api_device_id=hashlib.sha256(b'a' * 64).hexdigest(), api_connection_id='b' * 64,
                        api_key='', api_location="desktop", **kwargs)


@pytest.fixture
def desktops(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("本机模型不得由服务器直连")
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", fail)
    connections = get_context().desktop_connections
    owner, other = [connections.connect(api_device_token=s * 64)['connection_id'] for s in ('a', 'c')]
    try:
        yield connections, owner, other
    finally:
        connections.disconnect(owner)
        connections.disconnect(other)


def test_local_credentials_and_binding_are_isolated(tmp_path, desktops):
    connections, owner, other = desktops
    model = desktop_model()
    current = {'ai_models': [model_config()]}
    with bind_desktop_connection(other), pytest.raises(RequestValidationError):
        merge_ai_config(tmp_path, current, {'ai_models': [model]})
    with bind_desktop_connection(owner):
        saved = merge_ai_config(tmp_path, current, {'ai_models': [model]})
    assert saved['ai_models'][0]['api_key'] == ''
    public = ai_model_config.public_ai_config(saved)
    assert 'sk-sensitive' not in json.dumps(public)
    restored = merge_ai_config(tmp_path, saved, public, preserve_local_models=True)
    assert restored['ai_models'][0]['api_connection_id'] == model['api_connection_id']
    with pytest.raises(RequestValidationError):
        merge_ai_config(tmp_path, saved, {'ai_models': [{**model, 'base_url': 'https://other.invalid'}]}, preserve_local_models=True)
    with pytest.raises(ValueError, match='密钥'):
        ai_model_config.normalize_ai_model({**model, 'api_key': 'forbidden'})
    with pytest.raises(ai_model_config.SystemModelError):
        ai_model_config.system_model_input(model, model_config())
    assert ai_model_config.model_configuration_fingerprint(model) != ai_model_config.model_configuration_fingerprint(model_config())
    connections.disconnect(owner)
    with pytest.raises(DesktopUnavailable, match="配置本机 API"):
        connections.api_connection(model["api_device_id"])


def test_web_stream_reaches_only_owner_and_delivers_before_completion(desktops):
    connections, owner, other = desktops

    async def run():
        received = asyncio.Event()
        async def desktop():
            call, = (await asyncio.to_thread(connections.poll, owner, wait_seconds=3))['calls']
            assert call['operation'] == 'api.request'
            assert call['params']['url'].endswith('/chat/completions')
            assert 'authorization' not in call['params']['headers']
            assert json.loads(base64.b64decode(call['params']['data']))['stream']
            assert not connections.poll(other, wait_seconds=0)['calls']

            def send(seq, **part):
                body = {'id': call['id'], 'ok': True, 'api_part': {'seq': seq, **part}}
                assert not connections.complete(other, body)['accepted']
                assert connections.complete(owner, body)['accepted']
                assert connections.complete(owner, body)['accepted']

            send(0, status=200, content_type='text/event-stream')
            for seq, word in enumerate(['甲', '乙'], 1):
                payload = {'id': 'test', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'model',
                           'choices': [{'index': 0, 'delta': {'content': word, 'role': 'assistant'},
                                        'finish_reason': 'stop' if seq == 2 else None}]}
                data = 'data: ' + json.dumps(payload) + '\n\n'
                if seq == 2:
                    data += 'data: [DONE]\n\n'
                send(seq, data=base64.b64encode(data.encode()).decode())
                if seq == 1:
                    await asyncio.wait_for(received.wait(), 3)
            connections.complete(owner, {'id': call['id'], 'ok': True, 'result': {}})

        async def chat():
            binding = create_pydantic_model_binding(desktop_model())
            async with Agent(binding.model).run_stream('测试') as stream:
                chunks = []
                async for text in stream.stream_text(delta=True, debounce_by=None):
                    chunks.append(text)
                    received.set()
                assert chunks == ['甲', '乙']

        await asyncio.wait_for(asyncio.gather(desktop(), chat()), 6)
    asyncio.run(run())


def test_api_interruption_does_not_replay_or_change_device(desktops):
    connections, owner, other = desktops
    async def run():
        parts = connections.api_parts(desktop_model()['api_device_id'], {}, 5)
        task = asyncio.create_task(anext(parts))
        call, = (await asyncio.to_thread(connections.poll, owner, wait_seconds=2))['calls']
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert connections.poll(owner, wait_seconds=0)['calls'] == [{'id': call['id'], 'cancel': True}]
        assert not connections.complete(owner, {'id': call['id'], 'ok': True, 'result': {}})['accepted']
        assert not connections.poll(other, wait_seconds=0)['calls']
    asyncio.run(run())


@pytest.mark.parametrize("provider,style,path", [
    ("omlx", "openai_compatible", "/chat/completions"),
    ("openai", "openai_responses", "/responses"),
    ("anthropic", "anthropic_messages", "/v1/messages"),
    ("google", "google_gemini", ":generateContent"),
    ("alibaba", "openai_compatible", "/chat/completions"),
])
def test_native_provider_routes_calls_via_desktop(desktops, provider, style, path):
    from pydantic_ai.exceptions import ModelHTTPError

    connections, owner, _ = desktops

    async def run():
        config = desktop_model(provider_id=provider, api_style=style, base_url="https://models.example.invalid")
        binding = create_pydantic_model_binding(config)
        task = asyncio.create_task(Agent(binding.model).run("测试"))
        call, = (await asyncio.to_thread(connections.poll, owner, wait_seconds=3))["calls"]
        params = call["params"]
        assert params["method"] == "POST" and path in params["url"]
        assert "desktop-credential" not in json.dumps(params)
        error = base64.b64encode(b'{"error":{"message":"denied"}}').decode()
        for part in ({"seq": 0, "status": 401, "content_type": "application/json"}, {"seq": 1, "data": error}):
            connections.complete(owner, {"id": call["id"], "ok": True, "api_part": part})
        connections.complete(owner, {"id": call["id"], "ok": True, "result": {}})
        with pytest.raises(ModelHTTPError) as exc:
            await asyncio.wait_for(task, 3)
        assert exc.value.status_code == 401
        assert not connections.poll(owner, wait_seconds=0)["calls"]

    asyncio.run(run())


def test_api_queue_separates_requests_and_does_not_replay_partial_json(desktops):
    connections, owner, other = desktops

    async def run():
        binding = create_pydantic_model_binding(desktop_model())
        calls = [asyncio.create_task(Agent(binding.model).run(text)) for text in ("第一条", "第二条")]
        for _ in range(100):
            with connections.condition:
                if len(connections.connections[owner].queue) == 2:
                    break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("两个模型请求没有同时进入队列")
        for _ in calls:
            call, = connections.poll(owner, wait_seconds=0)["calls"]
            for part in ({"seq": 0, "status": 200, "content_type": "application/json"},
                         {"seq": 1, "data": "ew=="}):
                connections.complete(owner, {"id": call["id"], "ok": True, "api_part": part})
            connections.complete(owner, {"id": call["id"], "ok": False, "error": "本机 API 中断。"})
        from pydantic_ai.exceptions import ModelHTTPError
        for task in calls:
            with pytest.raises(ModelHTTPError) as exc:
                await asyncio.wait_for(task, 3)
            assert exc.value.status_code == 424
        for key in (owner, other):
            assert not connections.poll(key, wait_seconds=0)["calls"]

    asyncio.run(run())
