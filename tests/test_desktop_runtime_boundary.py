"""统一后端与本机执行器的边界验收；不连接真实浏览器、模型或店铺。"""
from concurrent.futures import ThreadPoolExecutor
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time
import urllib.request

from PIL import Image
import pytest
from pydantic_ai import CancellationToken, RunCancelled

from erp_web.context import get_context
from erp_web.http_handler import Handler
from http.server import ThreadingHTTPServer
from tests.account_test_utils import authenticated_headers
from erp_web.services.desktop_connection_service import DesktopConnections, DesktopUnavailable, bind_desktop_connection
from erp_web.services.ai_run_cancellation import bind_cancellation_token

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://detail.1688.com/offer/123.html'


def png():
    output = BytesIO()
    Image.new('RGB', (64, 64), 'blue').save(output, 'PNG')
    return output.getvalue()


def test_runtime_import_and_pipe_start_without_business_database(tmp_path):
    code = "import desktop_runtime.dispatcher,sys; assert not any(x.startswith('erp_web') for x in sys.modules)"
    subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True)
    process = subprocess.Popen([sys.executable, '-m', 'desktop_runtime', '--data-dir', str(tmp_path / 'runtime')],
        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert json.loads(process.stdout.readline()) == {'ready': True, 'pid': process.pid}
        process.stdin.write(json.dumps({'id': 'status', 'operation': 'config.read', 'params': {}, 'timeout': 5}) + '\n')
        process.stdin.flush()
        reply = json.loads(process.stdout.readline())
        assert reply == {'id': 'status', 'ok': True, 'result': {'models': {}}}
        process.stdin.close()
        assert process.wait(timeout=10) == 0
        assert not list((tmp_path / 'runtime').rglob('*.sqlite3'))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_backend_does_not_import_local_execution_implementations(tmp_path):
    code = "import erp_web.server,sys; assert not any(x.startswith('desktop_runtime') for x in sys.modules)"
    subprocess.run([sys.executable, '-c', code], cwd=ROOT,
                   env={**os.environ, 'ERP_APP_DIR': str(tmp_path)}, check=True)


def test_full_collection_over_http_shares_backend_product_and_asset():
    context = get_context()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    auth_headers = authenticated_headers(server)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base = f'http://127.0.0.1:{server.server_port}'

    def post(path, body, connection=''):
        request = urllib.request.Request(base + path, data=json.dumps(body).encode(),
            headers={'Content-Type': 'application/json', **auth_headers, **({'X-Champion-Desktop': connection} if connection else {})})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def desktop(connection):
        calls = post('/api/desktop/poll', {}, connection)['calls']
        assert len(calls) == 1 and calls[0]['operation'] == 'collect.read'
        call = calls[0]
        assert call['params']['product_url'] == URL
        post('/api/desktop/asset', {'id': call['id'], 'asset': {
            'url': 'https://example.test/product.png', 'data': base64.b64encode(png()).decode(), 'mime': 'image/png',
        }}, connection)
        post('/api/desktop/result', {'id': call['id'], 'ok': True, 'result': {
            'snapshot': {'url': URL, 'title': '采集测试商品', 'html': '<title>采集测试商品</title><script>{"buyerModel":{"userId":42}}</script><img src="https://example.test/product.png">',
                         'text': '采集测试商品', 'image_urls': ['https://example.test/product.png'], 'browser_tab_id': 'original'},
            'browserStatus': {'connected': True},
        }}, connection)

    try:
        connection = post('/api/desktop/connect', {})['connection_id']
        def availability(headers):
            with urllib.request.urlopen(urllib.request.Request(base + '/api/operation-availability', headers=headers)) as response:
                return json.load(response)
        assert availability(auth_headers)['desktop_reason']
        assert not availability({**auth_headers, 'X-Champion-Desktop': connection})['desktop_reason']
        browser_request = urllib.request.Request(base + '/api/desktop/connect', data=b'{}',
            headers={**auth_headers, 'Content-Type': 'application/json', 'Origin': base, 'Sec-Fetch-Mode': 'cors'})
        with pytest.raises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(browser_request)
        assert denied.value.code == 403 and json.load(denied.value)['error_code'] == 'DESKTOP_PROTOCOL_FORBIDDEN'
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(desktop, connection)
            result = post('/api/collect-resume', {'source_url': URL, 'browser_tab_id': 'original'}, connection)
            worker.result(timeout=10)
        assert result['ok'], result
        saved = result['product']
        with urllib.request.urlopen(urllib.request.Request(base + '/api/products-index', headers=auth_headers)) as response:
            items = json.load(response)['items']
        assert saved['product_id'] in {row.get('product_id') or row.get('id') for row in items}
        asset = saved['source']['image_pool'][0]
        assert asset['path'].startswith('data/images/')
        assert (context.paths.app_dir / asset['path']).read_bytes() == png()
        with urllib.request.urlopen(urllib.request.Request(base + asset['preview_url'], headers=auth_headers)) as response:
            assert response.read() == png()
        post('/api/desktop/disconnect', {}, connection)
        failed = post('/api/collect-resume', {'source_url': URL, 'browser_tab_id': 'original'})
        assert not failed['ok'] and failed['diagnostics']['error_code'] == 'DESKTOP_UNAVAILABLE'
        assert context.products.load_product_from_index(saved['product_id'])['source']['title'] == '采集测试商品'
        # 桌面断开后，后端普通读取仍使用原数据。
        with urllib.request.urlopen(urllib.request.Request(base + '/api/products-index', headers=auth_headers)) as response:
            assert json.load(response)['items']
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=3)


@pytest.mark.parametrize('sent', [False, True])
def test_disconnect_ends_calls_without_replay_or_cross_desktop_fallback(sent):
    broker = DesktopConnections()
    first = broker.connect()['connection_id']
    second = broker.connect()['connection_id']
    enqueued = Event()
    def caller():
        with bind_desktop_connection(first):
            enqueued.set()
            return broker.call('browser.status', timeout=3, params={})
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(caller)
            assert enqueued.wait(1)
            if sent:
                calls = broker.poll(first, wait_seconds=1)['calls']
                assert len(calls) == 1
            else:
                deadline = time.monotonic() + 1
                while not broker.connections[first].calls and time.monotonic() < deadline:
                    time.sleep(0.001)
            broker.disconnect(first)
            with pytest.raises(DesktopUnavailable) as error:
                future.result(timeout=2)
            assert error.value.outcome_unknown is sent
            assert broker.poll(second, wait_seconds=0)['calls'] == []
    finally:
        broker.close()


def test_native_cancellation_cancels_dispatched_local_call_and_ignores_late_result():
    broker = DesktopConnections()
    key = broker.connect()['connection_id']
    token = CancellationToken()
    def caller():
        with bind_desktop_connection(key), bind_cancellation_token(token):
            broker.call('cli.run', {'model': {'id': 'codex'}, 'prompt': '测试'}, timeout=3)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(caller)
            call = broker.poll(key, wait_seconds=1)['calls'][0]
            token.cancel()
            with pytest.raises(RunCancelled):
                future.result(timeout=2)
            assert broker.poll(key, wait_seconds=0)['calls'] == [{'id': call['id'], 'cancel': True}]
            assert not broker.complete(key, {'id': call['id'], 'ok': True, 'result': {'text': '过期结果'}})['accepted']
    finally:
        broker.close()


def test_local_model_configuration_is_not_saved_to_business_config(tmp_path):
    from desktop_runtime.config import LocalConfig
    from desktop_runtime.dispatcher import dispatch
    from erp_web.services import config_service
    from erp_web.services.desktop_connection_service import bind_desktop_connection
    from unittest.mock import patch
    local = LocalConfig(tmp_path / 'desktop')
    def call(operation, params=None, **kwargs):
        return dispatch(local, operation, params or {})
    incoming = {'ai_models': [{'id': 'local-browser', 'connection_type': 'browser',
                'browser_provider': 'gemini', 'browser_proxy': 'http://127.0.0.1:7890',
                'browser_profile': 'existing', 'browser_url': 'https://gemini.google.com/share/owned'}]}
    local.update({'local-browser': {key: value for key, value in incoming['ai_models'][0].items() if key in {'browser_proxy', 'browser_profile', 'browser_url'}}})
    with patch('erp_web.services.desktop_model_config_service.call_desktop', call), bind_desktop_connection('test'):
        merged = config_service.merge_ai_config(tmp_path, {}, incoming)
    model = merged['ai_models'][0]
    assert model['local_connection_id'] == 'local-browser'
    assert not {'browser_profile', 'browser_proxy', 'browser_url'} & model.keys()
    assert local.read()['local-browser']['browser_proxy'] == 'http://127.0.0.1:7890'
    assert local.model(model)['browser_profile'] == 'existing'
    local.update({'local-browser': {'browser_profile': 'changed'}})
    with pytest.raises(ValueError, match='配置已变化'):
        local.model(model)


def test_cli_image_probe_transfers_the_local_file_and_preserves_real_bytes(tmp_path, monkeypatch):
    from desktop_runtime import dispatcher
    from desktop_runtime.config import LocalConfig
    source = tmp_path / 'cli-result.png'
    source.write_bytes(png())
    monkeypatch.setattr(dispatcher, '_run_codex_cli_text', lambda *args: json.dumps({'can_generate_image': True, 'image_path': str(source)}))
    result = dispatcher.dispatch(LocalConfig(tmp_path / 'desktop'), 'cli.run', {
        'model': {'id': 'codex'}, 'prompt': '生成测试图片', 'probe_image': True,
    })
    output = json.loads(result['text'])
    assert 'image_path' not in output
    assert base64.b64decode(output['image_base64']) == png()


def test_backend_cannot_replace_local_command_through_model_parameters(tmp_path, monkeypatch):
    from desktop_runtime import dispatcher
    from desktop_runtime.config import LocalConfig
    local = LocalConfig(tmp_path)
    local.update({'cli': {'command': '/trusted/codex'}})
    observed = []
    monkeypatch.setattr(dispatcher, '_run_codex_cli_text', lambda directory, model, *args: observed.append(model['command']) or '{}')
    dispatcher.dispatch(local, 'cli.run', {'model': {'id': 'cli', 'command': 'untrusted command'}, 'prompt': '测试'})
    assert observed == ['/trusted/codex']


def test_native_deferred_job_keeps_the_initiating_desktop_when_other_pages_connect(tmp_path):
    import asyncio
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel
    from erp_web.services.desktop_connection_service import current_desktop_connection
    from erp_web.services.agent_job_service import AgentJobService
    from tests.test_native_agent_integration import binding, body, service, tools
    observed = []
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
            yield '已完成。'
        else:
            yield {0: DeltaToolCall(name='local_job', json_args='{"draft_id":"selected"}', tool_call_id='owned-call')}
    ui = service(tmp_path, FunctionModel(stream_function=model), tools(binding(
        'local_job', lambda args, ctx: observed.append(current_desktop_connection()) or {'ok': True}, external=True, write=True)))
    with bind_desktop_connection('initiating-desktop'):
        asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    row = ui.call_store.work()[0]
    assert json.loads(row['execution_json'])['desktop_connection'] == 'initiating-desktop'
    jobs = AgentJobService(ui_service=ui, job_readers={})
    try:
        with bind_desktop_connection('another-desktop'):
            jobs.execute_or_reconcile(row)
        assert observed == ['initiating-desktop']
        receipt = ui.call_store.receipt(row['conversation_id'], row['tool_call_id'])
        assert receipt['status'] == 'completed'
    finally:
        jobs.close()


def test_background_image_batch_keeps_original_desktop_after_page_context_changes():
    from erp_web.services.desktop_connection_service import current_desktop_connection
    from erp_web.services.image_batch_service import run_image_batch
    context = get_context()
    observed = []
    completed = Event()
    def process(source):
        observed.append(current_desktop_connection())
        return {'ok': True, 'imagePoolItems': [{'id': 'generated', 'preview_url': '/file?path=generated.png'}]}
    def persist(result):
        observed.append(current_desktop_connection())
        completed.set()
    with bind_desktop_connection('initiating-desktop'):
        result = run_image_batch(store=context.image_batches,
            app_dir=context.paths.app_dir, product_id='product', prompt='修改图片',
            sources=[{'id': 'original'}], process=process, persist=persist, background=True)
    with bind_desktop_connection('another-desktop'):
        assert completed.wait(3)
    assert result['ok']
    assert observed == ['initiating-desktop', 'initiating-desktop']


def test_local_cli_deadline_terminates_only_the_started_process(tmp_path):
    from desktop_runtime.cli import _run_codex_cli_text
    import shlex
    script = tmp_path / 'cli-fixture.py'
    pid = tmp_path / 'owned.pid'
    script.write_text(f'import os,time\nfrom pathlib import Path\nPath({str(pid)!r}).write_text(str(os.getpid()))\ntime.sleep(60)\n')
    with pytest.raises(TimeoutError, match='超时'):
        _run_codex_cli_text(tmp_path, {'command': f'{shlex.quote(sys.executable)} {shlex.quote(str(script))}'}, '测试取消', 1)
    child_id = int(pid.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child_id, 0)


def test_model_transport_cannot_override_local_browser_url_with_an_alias(tmp_path):
    from desktop_runtime.config import LocalConfig
    config = LocalConfig(tmp_path)
    config.update({'browser': {'browser_url': 'https://gemini.google.com/share/owned'}})
    effective = config.model({'id': 'browser', 'url': 'http://untrusted.test', 'browser_url': 'http://untrusted.test'})
    assert effective['browser_url'] == 'https://gemini.google.com/share/owned'
    assert 'url' not in effective


def test_missing_canvas_connection_uses_only_matching_public_preset(tmp_path, monkeypatch):
    from desktop_runtime.config import LocalConfig
    from erp_shared.desktop import LOCAL_MODEL_FIELDS, local_configuration_fingerprint
    from erp_web.services import ai_model_config, desktop_model_config_service as settings

    config = LocalConfig(tmp_path)
    preset = ai_model_config.browser_model_presets()[0]["model"]
    fields = {key: preset[key] for key in LOCAL_MODEL_FIELDS if key in preset}
    binding = {key: value for key, value in preset.items() if key not in LOCAL_MODEL_FIELDS}
    binding["local_connection_id"] = binding["id"]
    binding["local_config_fingerprint"] = local_configuration_fingerprint(fields)
    monkeypatch.setattr(settings, "current_desktop_connection", lambda: "dev")
    monkeypatch.setattr(settings, "call_desktop", lambda *args, **kwargs: {"models": config.read()})

    assert config.model({**binding, "browser_url": "https://untrusted.test"})["browser_url"] == fields["browser_url"]
    assert settings.local_models_view([binding])[0]["browser_url"] == fields["browser_url"]
    assert config.read() == {}
    custom = {**binding, "local_config_fingerprint": local_configuration_fingerprint({**fields, "browser_profile": "other"})}
    assert settings.prepare_local_model(custom) == custom
    assert "browser_url" not in settings.local_models_view([custom])[0]
    with pytest.raises(ValueError, match="尚未配置"):
        config.model(custom)
    config.update({binding["id"]: {"browser_profile": "mine"}})
    with pytest.raises(ValueError, match="已变化"):
        config.model(binding)


def test_managed_canvas_url_from_admin_overrides_local_url_without_breaking_fingerprint(tmp_path):
    from desktop_runtime.config import LocalConfig
    from erp_shared.desktop import local_configuration_fingerprint

    config = LocalConfig(tmp_path)
    saved_fields = {
        "browser_mode": "managed_profile",
        "browser_profile": "canvas",
        "browser_proxy": "http://127.0.0.1:7890",
        "browser_url": "https://gemini.google.com/share/old-local",
    }
    config.update({"gemini_canvas_browser": saved_fields})
    model_binding = {
        "id": "gemini_canvas_browser",
        "connection_type": "browser",
        "browser_provider": "gemini",
        "canvas_managed": True,
        "canvas_url": "https://gemini.google.com/share/admin-updated-v2",
        "local_connection_id": "gemini_canvas_browser",
        "local_config_fingerprint": local_configuration_fingerprint(saved_fields),
    }
    effective = config.model(model_binding)
    assert effective["browser_url"] == "https://gemini.google.com/share/admin-updated-v2"
    assert effective["browser_proxy"] == "http://127.0.0.1:7890"

    with pytest.raises(ValueError, match="Gemini Canvas"):
        config.model({**model_binding, "canvas_url": "https://untrusted.test/share/evil"})


def test_browser_model_ignores_and_cleans_legacy_cli_fields_in_local_fingerprint(tmp_path):
    import json
    from desktop_runtime.config import LocalConfig
    from erp_shared.browser_ai import canvas_connection_defaults
    from erp_shared.desktop import local_configuration_fingerprint

    config = LocalConfig(tmp_path)
    defaults = canvas_connection_defaults()
    # 模拟旧版前端将 CLI 默认字段误写入 browser 模型的 desktop-connections.json。
    config.path.parent.mkdir(parents=True, exist_ok=True)
    config.path.write_text(json.dumps({
        "gemini_canvas_browser": {
            **defaults,
            "command": "",
            "profile": "",
            "sandbox": "read-only",
        }
    }))
    model_binding = {
        "id": "gemini_canvas_browser",
        "connection_type": "browser",
        "browser_provider": "gemini",
        "canvas_managed": True,
        "canvas_url": defaults["browser_url"],
        "local_connection_id": "gemini_canvas_browser",
        "local_config_fingerprint": local_configuration_fingerprint(defaults, connection_type="browser"),
    }
    effective = config.model(model_binding)
    assert effective["browser_url"] == defaults["browser_url"]
    assert "sandbox" not in effective
    assert "command" not in effective

    # 下次更新 browser 字段时自动清理残留 CLI 字段，返回一致的 browser 指纹。
    updated = config.update({"gemini_canvas_browser": {**defaults, "browser_proxy": "http://127.0.0.1:7890"}})
    assert set(updated["models"]["gemini_canvas_browser"]) == set(defaults)
    assert updated["fingerprints"]["gemini_canvas_browser"] == local_configuration_fingerprint(
        {**defaults, "browser_proxy": "http://127.0.0.1:7890"},
        connection_type="browser",
    )


def _delegation_context(monkeypatch, broker):
    from types import SimpleNamespace
    import erp_web.context as context_module
    monkeypatch.setattr(context_module, 'get_context', lambda: SimpleNamespace(desktop_connections=broker))


def test_web_image_delegation_only_uses_the_single_online_desktop(monkeypatch):
    from erp_web.services.desktop_connection_service import current_desktop_connection, delegate_desktop_connection
    broker = DesktopConnections()
    _delegation_context(monkeypatch, broker)
    try:
        assert broker.delegate_connection() == ''
        first = broker.connect()['connection_id']
        assert broker.delegate_connection() == first
        with delegate_desktop_connection():
            assert current_desktop_connection() == first
        # 多台在线时不猜设备，网页改走交接；请求自带连接时沿用原连接。
        second = broker.connect()['connection_id']
        assert broker.delegate_connection() == ''
        with delegate_desktop_connection():
            assert current_desktop_connection() == ''
        with bind_desktop_connection(second), delegate_desktop_connection():
            assert current_desktop_connection() == second
        broker.disconnect(second)
        assert broker.delegate_connection() == first
    finally:
        broker.close()


def test_delegated_desktop_only_accepts_canvas_image_and_collect_read_operations(monkeypatch):
    from erp_web.services.desktop_connection_service import delegate_desktop_connection
    broker = DesktopConnections()
    _delegation_context(monkeypatch, broker)
    key = broker.connect()['connection_id']
    model = {'id': 'canvas', 'connection_type': 'browser', 'browser_provider': 'gemini'}
    try:
        with delegate_desktop_connection():
            for operation, params in (('browser.status', {}),
                                      ('auth.open', {'url': 'https://example.com'}),
                                      ('cli.run', {'model': model, 'prompt': '测试'})):
                with pytest.raises(DesktopUnavailable, match='桌面端'):
                    broker.call(operation, params, timeout=1)
            assert broker.poll(key, wait_seconds=0)['calls'] == []

            from contextvars import copy_context
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(copy_context().run, lambda: broker.call(
                    'canvas.check', {'model': model, 'force_login': False, 'timeout_seconds': 5}, timeout=3))
                call = broker.poll(key, wait_seconds=1)['calls'][0]
                assert call['operation'] == 'canvas.check'
                broker.complete(key, {'id': call['id'], 'ok': True, 'result': {'ok': True}})
                assert future.result(timeout=2) == {'ok': True}

                collect_future = pool.submit(copy_context().run, lambda: broker.call(
                    'collect.read', {'product_url': URL}, timeout=3))
                collect_call = broker.poll(key, wait_seconds=1)['calls'][0]
                assert collect_call['operation'] == 'collect.read'
                broker.complete(key, {'id': collect_call['id'], 'ok': True, 'result': {'snapshot': {'url': URL}}})
                assert collect_future.result(timeout=2) == {'snapshot': {'url': URL}, 'uploaded_assets': {}}
        # 离开委派范围后恢复为无连接，不残留到后续请求。
        with pytest.raises(DesktopUnavailable):
            broker.call('canvas.check', {'model': model, 'force_login': False, 'timeout_seconds': 5}, timeout=1)
    finally:
        broker.close()


def test_operation_availability_lists_delegated_canvas_image_use_case(monkeypatch):
    from erp_web.services import operation_availability as availability
    canvas = {'id': 'canvas', 'connection_type': 'browser', 'browser_provider': 'gemini'}
    monkeypatch.setattr(availability.ai_model_config, 'resolve_ai_model', lambda config, use_case: canvas)
    monkeypatch.setattr(availability, 'delegate_connection_id', lambda: 'online-desktop')
    assert availability.delegated_use_cases({}, ['image.translate'], connection_id='') == ['image.translate']
    # 当前请求已来自桌面、没有在线桌面或模型不是 Canvas 时，不声明代执行。
    assert availability.delegated_use_cases({}, ['image.translate'], connection_id='this-desktop') == []
    assert availability.delegated_use_cases({}, ['global.chat'], connection_id='') == []
    monkeypatch.setattr(availability, 'delegate_connection_id', lambda: '')
    assert availability.delegated_use_cases({}, ['image.translate'], connection_id='') == []
    monkeypatch.setattr(availability, 'delegate_connection_id', lambda: 'online-desktop')
    monkeypatch.setattr(availability.ai_model_config, 'resolve_ai_model', lambda config, use_case: {'id': 'cli', 'connection_type': 'cli'})
    assert availability.delegated_use_cases({}, ['image.translate'], connection_id='') == []


def test_only_web_manual_image_routes_delegate_to_online_desktop(monkeypatch):
    from erp_web.facades import image_facade
    from erp_web.services.desktop_connection_service import current_desktop_connection
    delegated = {path for path, handler in image_facade.IMAGE_PAYLOAD_HANDLERS.items() if handler.__qualname__.startswith('_delegated.')}
    assert delegated == {'/api/draft-images/process', '/api/draft-images/generate-set', '/api/image-translate', '/api/image-edit'}
    broker = DesktopConnections()
    _delegation_context(monkeypatch, broker)
    try:
        key = broker.connect()['connection_id']
        assert image_facade._delegated(lambda body: (current_desktop_connection(), 200))({}) == (key, 200)
        assert current_desktop_connection() == ''
    finally:
        broker.close()


def test_canvas_batch_rebinds_to_reconnected_same_session_desktop_without_cross_session_fallback(monkeypatch):
    from erp_web.services.desktop_connection_service import current_desktop_connection
    broker = DesktopConnections()
    broker.RECONNECT_WAIT_SECONDS = 2.0
    _delegation_context(monkeypatch, broker)
    first = broker.connect(session_hash='session-a')['connection_id']
    other = broker.connect(session_hash='session-b')['connection_id']
    model = {'id': 'canvas', 'connection_type': 'browser', 'browser_provider': 'gemini'}
    try:
        broker.disconnect(first)
        reconnected = {}
        def reconnect_same_session():
            time.sleep(0.15)
            reconnected['key'] = broker.connect(session_hash='session-a')['connection_id']
            call = broker.poll(reconnected['key'], wait_seconds=1)['calls'][0]
            broker.complete(reconnected['key'], {'id': call['id'], 'ok': True, 'result': {'ok': True, 'ready_accounts': 2}})
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(reconnect_same_session)
            with bind_desktop_connection(first, session_hash='session-a'):
                result = broker.call('canvas.check', {'model': model, 'force_login': False, 'timeout_seconds': 5}, timeout=3)
                assert current_desktop_connection() == reconnected['key']
            worker.result(timeout=2)
        assert result == {'ok': True, 'ready_accounts': 2}
        # 绝不能误切到其他登录会话的连接。
        assert broker.poll(other, wait_seconds=0)['calls'] == []
    finally:
        broker.close()


def test_overlapping_desktop_poll_supersedes_orphaned_waiter_without_400_or_dropping_calls(monkeypatch):
    from urllib.parse import urlsplit
    from erp_web.http_route_units import desktop_routes

    broker = DesktopConnections()
    key = broker.connect(session_hash='session-a')['connection_id']
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            stale_poll = pool.submit(broker.poll, key, wait_seconds=5)
            deadline = time.monotonic() + 2
            while not broker.connections[key].polling and time.monotonic() < deadline:
                time.sleep(0.01)
            assert broker.connections[key].polling is True

            # 模拟链路闪断后桌面端在旧长轮询尚未退出前发起新 poll：旧 poll 立即空返回且不报 400。
            fresh_poll = pool.submit(broker.poll, key, wait_seconds=2)
            assert stale_poll.result(timeout=2) == {'ok': True, 'calls': []}

            # 入队新调用仅由最新 poll 领取，不会丢进旧连接或重复派发。
            from contextvars import copy_context
            with bind_desktop_connection(key, session_hash='session-a'):
                caller = pool.submit(copy_context().run, broker.call, 'canvas.accounts', {}, timeout=2)
                delivered = fresh_poll.result(timeout=2)['calls']
                assert len(delivered) == 1
                assert delivered[0]['operation'] == 'canvas.accounts'
                broker.complete(key, {'id': delivered[0]['id'], 'ok': True, 'result': {'accounts': []}})
                assert caller.result(timeout=2) == {'accounts': []}
        assert broker.connections[key].polling is False
    finally:
        broker.close()

    # 响应写回遇到客户端断开（BrokenPipeError）时安静返回，不再抛出 500 级联异常。
    class DisconnectedHandler:
        path = '/api/desktop/poll'

        def read_body(self):
            return {}

        def send_json(self, payload, status=200):
            raise BrokenPipeError(32, 'Broken pipe')

    monkeypatch.setitem(desktop_routes.POST_HANDLERS, '/api/desktop/poll', lambda _body: {'ok': True, 'calls': []})
    assert desktop_routes.handle_post(DisconnectedHandler(), urlsplit('/api/desktop/poll')) is True

    # 客户端退出时，disconnect 可先于最后一个长轮询返回。409 写回失败也不能二次响应。
    def unavailable(_body):
        raise DesktopUnavailable()

    monkeypatch.setitem(desktop_routes.POST_HANDLERS, '/api/desktop/poll', unavailable)
    assert desktop_routes.handle_post(DisconnectedHandler(), urlsplit('/api/desktop/poll')) is True


def test_call_timeout_while_connected_does_not_abort_queued_image_batch(tmp_path):
    from erp_web.services.image_batch_service import run_image_batch
    from erp_web.stores.image_batch_store import ImageBatchStore

    broker = DesktopConnections()
    key = broker.connect(session_hash='session-timeout')['connection_id']
    try:
        with bind_desktop_connection(key, session_hash='session-timeout'):
            with pytest.raises(DesktopUnavailable) as exc_info:
                broker.call('canvas.edit', {'model': {'id': 'gemini_canvas_browser'}, 'prompt': 'p', 'images': []}, timeout=0.05)
        assert exc_info.value.code == 'DESKTOP_CALL_TIMEOUT'
        assert exc_info.value.outcome_unknown is False
    finally:
        broker.close()

    # 1) 单图超时（DESKTOP_CALL_TIMEOUT）不应连坐中止同批次后续排队图片。
    store = ImageBatchStore(tmp_path / 'batches.sqlite3')
    executed: list[str] = []

    def process_with_timeout(source: dict) -> dict:
        executed.append(source['id'])
        if source['id'] == 's1':
            raise DesktopUnavailable('等待本机操作超时，此操作尚未发送到桌面端。', outcome_unknown=False, code='DESKTOP_CALL_TIMEOUT')
        return {'ok': True, 'imagePoolItems': [{'id': f"out-{source['id']}", 'preview_url': 'https://example.test/ok.png'}]}

    res1 = run_image_batch(
        store=store,
        app_dir=tmp_path,
        product_id='prod-1',
        prompt='test',
        sources=[{'id': 's1'}, {'id': 's2'}],
        process=process_with_timeout,
        persist=lambda _r: None,
        max_workers=1,
    )
    assert executed == ['s1', 's2']
    assert res1['image_batch']['success'] == 1 and res1['image_batch']['failed'] == 1

    # 2) 真实桌面断连（DESKTOP_UNAVAILABLE）仍立即中止同批次未发送排队图。
    executed_disconnect: list[str] = []

    def process_with_disconnect(source: dict) -> dict:
        executed_disconnect.append(source['id'])
        raise DesktopUnavailable('发起操作的桌面连接已断开，请在原桌面端重新登录。')

    res2 = run_image_batch(
        store=store,
        app_dir=tmp_path,
        product_id='prod-1',
        prompt='test',
        sources=[{'id': 'd1'}, {'id': 'd2'}],
        process=process_with_disconnect,
        persist=lambda _r: None,
        max_workers=1,
    )
    assert executed_disconnect == ['d1']
    assert res2['image_batch']['failed'] == 2
    assert '此图片尚未发送' in res2['image_batch']['items'][1]['error']


def test_desktop_poll_pushes_available_update_over_http_without_busy_looping(tmp_path, monkeypatch):
    import hashlib
    from deploy.publish_desktop import publish
    from erp_web.services import desktop_version_policy

    root = tmp_path / 'desktop-updates'
    installer = tmp_path / 'ERP.dmg'
    installer.write_bytes(b'installer-bytes')
    publish(
        root=root,
        platform='darwin',
        arch='arm64',
        version='1.9.0',
        installer=installer,
        sha256=hashlib.sha256(installer.read_bytes()).hexdigest(),
        policy='optional',
    )
    monkeypatch.setattr(desktop_version_policy, 'RELEASES', root)

    # 1) 单元级验证：首次 poll 立即返回 desktop_update；同版本二次 poll 正常等待不忙等；发新版后再次立即返回。
    broker = DesktopConnections()
    key = broker.connect(session_hash='session-update', client='darwin-arm64/1.2.8')['connection_id']
    try:
        started = time.monotonic()
        first = broker.poll(key, wait_seconds=2)
        assert time.monotonic() - started < 0.5
        assert first == {
            'ok': True,
            'calls': [],
            'desktop_update': {'version': '1.9.0', 'minimum': '0.0.0', 'required': False},
        }

        started = time.monotonic()
        second = broker.poll(key, wait_seconds=0.15)
        assert time.monotonic() - started >= 0.1
        assert second['desktop_update'] == {'version': '1.9.0', 'minimum': '0.0.0', 'required': False}

        publish(
            root=root,
            platform='darwin',
            arch='arm64',
            version='1.9.1',
            installer=installer,
            sha256=hashlib.sha256(installer.read_bytes()).hexdigest(),
            policy='required',
        )
        started = time.monotonic()
        third = broker.poll(key, wait_seconds=2)
        assert time.monotonic() - started < 0.5
        assert third['desktop_update'] == {'version': '1.9.1', 'minimum': '1.9.1', 'required': True}
    finally:
        broker.close()

    # 2) HTTP 路由级验证：X-Champion-Client 在 /api/desktop/connect 与 /api/desktop/poll 之间透传并触发推送。
    # 降回可选策略以便 1.2.8 可以通过 connect 时的最低版本校验。
    from deploy.publish_desktop import change_policy
    change_policy(root, 'darwin', 'arm64', '1.9.1', 'optional', '0.0.0')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    auth_headers = authenticated_headers(server)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        connect_req = urllib.request.Request(
            base + '/api/desktop/connect',
            data=b'{}',
            headers={'Content-Type': 'application/json', **auth_headers, 'X-Champion-Client': 'darwin-arm64/1.2.8'},
        )
        with urllib.request.urlopen(connect_req, timeout=5) as resp:
            conn_id = json.load(resp)['connection_id']

        poll_req = urllib.request.Request(
            base + '/api/desktop/poll',
            data=b'{}',
            headers={
                'Content-Type': 'application/json',
                **auth_headers,
                'X-Champion-Client': 'darwin-arm64/1.2.8',
                'X-Champion-Desktop': conn_id,
            },
        )
        with urllib.request.urlopen(poll_req, timeout=5) as resp:
            payload = json.load(resp)
        assert payload['ok'] is True
        assert payload['calls'] == []
        assert payload['desktop_update'] == {'version': '1.9.1', 'minimum': '0.0.0', 'required': False}

        disconnect_req = urllib.request.Request(
            base + '/api/desktop/disconnect',
            data=b'{}',
            headers={'Content-Type': 'application/json', **auth_headers, 'X-Champion-Desktop': conn_id},
        )
        with urllib.request.urlopen(disconnect_req, timeout=5):
            pass
    finally:
        server.shutdown()
        server.server_close()


def test_find_chrome_path_prefers_env_override(monkeypatch, tmp_path: Path) -> None:
    from desktop_runtime import browser_debug_service

    fake_browser = tmp_path / "Google Chrome"
    fake_browser.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("ERP_CHROME_PATH", str(fake_browser))
    monkeypatch.setattr(browser_debug_service.shutil, "which", lambda _command: None)

    assert browser_debug_service.find_chrome_path() == str(fake_browser)


def test_find_chrome_path_detects_macos_chrome_candidate(monkeypatch) -> None:
    from desktop_runtime import browser_debug_service

    expected = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    monkeypatch.delenv("ERP_CHROME_PATH", raising=False)
    monkeypatch.delenv("CHROME_PATH", raising=False)
    monkeypatch.delenv("BROWSER_PATH", raising=False)
    monkeypatch.setattr(browser_debug_service.sys, "platform", "darwin")
    monkeypatch.setattr(browser_debug_service.shutil, "which", lambda _command: None)
    monkeypatch.setattr(browser_debug_service.Path, "exists", lambda self: str(self) == expected)

    assert browser_debug_service.find_chrome_path() == expected
