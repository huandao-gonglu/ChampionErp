"""启动恢复只领取领域 Job，模型运行使用独立投递器。"""

import threading
from erp_web.account_runtime import AccountRuntime
from erp_web.context import get_context
from tests.account_test_utils import _password_hash


def test_native_job_scanner_recovers_and_stops(monkeypatch):
    stopped = threading.Event()
    calls = []
    runtime = AccountRuntime(get_context())
    user = runtime.store.create_user('admin@example.com', '管理员', _password_hash(), admin=True)
    context = runtime.context_for(user)
    context._agent_calls = object()

    class Service:
        def scan(self):
            calls.append("scan")
            if calls.count("scan") == 2:
                stopped.set()

        def close(self):
            calls.append("close")

    from erp_web.facades import ai_chat_facade
    monkeypatch.setattr(
        ai_chat_facade,
        "build_job_service",
        lambda received: Service() if received is context else None,
    )
    runtime.start()
    assert stopped.wait(5)
    runtime.close()
    assert runtime._worker.daemon and not runtime._worker.is_alive()
    assert calls == ["scan", "scan", "close"]


def test_agent_job_service_reloads_fresh_conversation_service_on_resume(tmp_path, monkeypatch):
    """后台续跑与工具执行必须读取最新 AI 配置，不能复用进程启动时缓存的旧模型/旧工具集。"""
    from erp_web.facades.ai_chat_facade import build_job_service
    from erp_web.services.agent_job_service import AgentJobService
    from erp_web.services.ai_chat_detached_runner import get_detached_chat_runner
    from erp_web.services.ai_tool_registry import AiToolSet
    from pydantic_ai.models.function import FunctionModel
    from tests.test_native_agent_integration import CONVERSATION, body, service

    # 1) build_job_service 必须显式装配 conversation_factory。
    built = build_job_service(get_context())
    try:
        assert callable(built.conversation_factory)
    finally:
        built.close()

    # 2) 旧 ui_service 指向旧模型，后续配置切换后 factory 返回新模型 ui_service。
    used_models: list[str] = []

    async def stale_model(messages, info):
        used_models.append("stale")
        yield "旧模型不应被后台恢复调用。"

    async def fresh_model(messages, info):
        used_models.append("fresh")
        yield "后台已使用最新配置模型恢复。"

    stale_ui = service(tmp_path, FunctionModel(stream_function=stale_model), AiToolSet("global.chat", {}))
    fresh_ui = service(tmp_path, FunctionModel(stream_function=fresh_model), AiToolSet("global.chat", {}))
    # 共享同一个 run_registry / call_store / message_store（与生产环境同一 AppContext 一致）。
    fresh_ui.run_registry = stale_ui.run_registry
    fresh_ui.call_store = stale_ui.call_store
    fresh_ui.claim_store = stale_ui.claim_store
    fresh_ui.chat_service.message_store = stale_ui.chat_service.message_store
    fresh_ui.chat_service.call_store = stale_ui.chat_service.call_store

    # 放入一条待后台投递的消息（不经 HTTP 路径运行，交由 AgentJobService._scan 唤醒）。
    stale_ui.accept_text(CONVERSATION, "msg_after_config_change", "继续处理")
    # 释放 accept_text 里 prepare_accepted 占用的互斥（这里直接用 accept_input 模拟排队/后台续跑）。
    stale_ui.run_registry.release(CONVERSATION)

    done = threading.Event()
    real_submit = get_detached_chat_runner().submit

    def tracked_submit(coro):
        async def _wrap():
            try:
                return await coro
            finally:
                done.set()
        return real_submit(_wrap())

    monkeypatch.setattr(get_detached_chat_runner(), "submit", tracked_submit)

    factory_calls = 0

    def make_fresh():
        nonlocal factory_calls
        factory_calls += 1
        return fresh_ui

    worker = AgentJobService(ui_service=stale_ui, job_readers={}, conversation_factory=make_fresh)
    try:
        worker.scan()
        assert done.wait(10)
    finally:
        worker.close()

    assert factory_calls == 1
    assert used_models == ["fresh"]
