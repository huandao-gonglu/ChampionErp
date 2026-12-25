"""网页对话翻译草稿：从发现工具到 API 出图或同一操作交接桌面。"""

import asyncio
import base64
import json

import pytest
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from erp_web.context import get_context
from erp_web.facades.agent_capability_facade import build_global_chat_toolset
from erp_web.facades.image_facade import continue_image_operation
from erp_web.runtime_units.draft_image_prepare import prepare_draft_images
from erp_web.schemas.image_capabilities import DraftImagesPrepareRequest, DraftImagesPrepareResult
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import ai_direct_request_service, image_set_service
from erp_web.services.agent_job_service import AgentJobService
from erp_web.services.desktop_connection_service import bind_desktop_connection
from erp_web.services.operation_availability import ImageDesktopRequired
from threading import Event
from tests.ai_code_mode_helpers import business_returns
from tests.test_ai_direct_request_service import _binding
from tests.test_draft_image_prepare import wait_result
from tests.test_draft_image_workbench import finish
from tests.test_image_sets import image_model, plan, setup_sources
from tests.test_native_agent_integration import CONVERSATION, body, service
from tests.test_operation_availability import local_config


@pytest.mark.parametrize("desktop", [False, True], ids=["网页使用-API", "网页交接桌面"])
def test_web_chat_translates_only_requested_draft_images(monkeypatch, app_dir, desktop):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    (app_dir / "reference-common.png").unlink()
    inputs = []
    config = context.config.load_app_config()
    if desktop:
        config["ai_models"].insert(0, local_config()["ai_models"][0])
        config["ai_use_case_bindings"]["image.translate"] = {"model_id": "canvas"}
        monkeypatch.setattr(context.config, "load_app_config", lambda: config)
    else:
        monkeypatch.setattr(ai_direct_request_service, "create_pydantic_model_binding",
                            lambda *args, **kwargs: _binding(required=("image_edit",)))

        def generate(**kwargs):
            inputs.append(kwargs["source_id"])
            return [{"source_id": kwargs["source_id"], "bytes": raw, "suffix": ".png"}]

        monkeypatch.setattr(ai_direct_request_service, "_image_request", generate)

    async def chat_model(messages, info):
        instructions = info.instructions or ""
        assert "本次操作没有可用的本机执行器" not in instructions
        assert "当前操作需要本机执行器" not in instructions
        tools = {tool.name for tool in info.function_tools}
        if "image_translate" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["image_translate"]}', tool_call_id="find")}
        elif not business_returns(messages):
            assert "async def image_translate(" not in instructions
            yield {0: DeltaToolCall(name="image_translate", tool_call_id="translate",
                                    json_args=json.dumps({"product_id": product["product_id"], "draft_id": draft["draft_id"],
                                                          "source_image_ids": ["common", "red"]}))}
        else:
            yield "按图片处理回执报告实际结果。"

    toolset = build_global_chat_toolset(context)
    assert all(toolset.get(name).direct_only for name in ("draft_images_prepare", "image_translate", "image_edit"))
    ui = service(app_dir, FunctionModel(stream_function=chat_model), toolset)
    chunks = []
    asyncio.run(ui.prepare_run(body("翻译当前草稿中包含中文的图片")).stream(chunks.append))
    assert b'"type":"error"' not in b"".join(chunks)
    if desktop:
        # 网页端无在线桌面时先暂停等待自动启动桌面，此时尚未把错误返回给 AI。
        pending_ui = ui.dump_ui_messages(CONVERSATION)
        assert [row["kind"] for row in pending_ui["pending_tool_calls"]] == ["desktop"]
        assert pending_ui["pending_tool_calls"][0]["tool_call_id"] == "translate"
        assert not business_returns(ui.chat_service.trusted_history(CONVERSATION))
        # 启动桌面失败后才结算为 IMAGE_DESKTOP_REQUIRED 并恢复 AI。
        resumed = Event()
        orig_finish = ui.finish_claims
        def track_finish(cid, status, error_code=""):
            orig_finish(cid, status, error_code)
            if cid == CONVERSATION:
                resumed.set()
        monkeypatch.setattr(ui, "finish_claims", track_finish)
        failed = ui.resolve_desktop_calls(CONVERSATION, "fail", call_ids=["translate"], reason="无法拉起桌面端。")
        assert failed["failed"] == 1
        worker = AgentJobService(ui_service=ui, job_readers={})
        try:
            worker.scan()
            assert resumed.wait(5)
        finally:
            worker.close()
        output = business_returns(ui.chat_service.trusted_history(CONVERSATION))[-1].content
        assert output == json.loads(context.agent_calls.receipt(CONVERSATION, "translate")["output_json"])
        error = output["error"]
        assert error["code"] == "IMAGE_DESKTOP_REQUIRED"
        assert "无法拉起桌面端" in error["message"]
        action = error["details"]["desktop_image_action"]
        request = error["details"]["request"]
        assert request["target_language"] == draft["language"]
        assert request["draft_image_strategy"] == "replace_selected"
        assert context.image_batches.latest_for_draft(draft["draft_id"]) is None
        with pytest.raises(RequestValidationError, match="桌面端"):
            continue_image_operation(action)
        broker = context.desktop_connections
        key = broker.connect()["connection_id"]
        with bind_desktop_connection(key):
            initial, status = continue_image_operation(action)
        assert status == 200
        check, = broker.poll(key, wait_seconds=2)["calls"]
        assert check["operation"] == "canvas.check"
        broker.complete(key, {"id": check["id"], "ok": True, "result": {"ok": True}})
        edit, = broker.poll(key, wait_seconds=2)["calls"]
        assert edit["operation"] == "canvas.edit"
        inputs.extend(image["id"] for image in edit["params"]["images"])
        broker.complete(key, {"id": edit["id"], "ok": True, "result": {"images": [
            {"source_id": "red", "data": base64.b64encode(raw).decode(), "mime": "image/png"}
        ]}})
        batch = finish(draft["draft_id"])["image_batch"]
        assert initial["image_batch"]["conversation_id"] == batch["conversation_id"]
        with bind_desktop_connection(key):
            restored, status = continue_image_operation(action)
        assert status == 200 and restored["image_batch"] == batch
        assert not broker.poll(key, wait_seconds=0)["calls"]
    else:
        output = business_returns(ui.chat_service.trusted_history(CONVERSATION))[-1].content
        assert output == json.loads(context.agent_calls.receipt(CONVERSATION, "translate")["output_json"])
        assert output["status"] == "partial"
        assert (output["success_count"], output["failed_count"]) == (1, 1)
        batch = context.image_batches.get(output["batch_id"]).snapshot()

    assert inputs == ["red"]
    assert [(row["source_id"], row["status"]) for row in batch["items"]] == [("common", "failed"), ("red", "success")]
    replacement, = batch["items"][1]["result_asset_ids"]
    saved = context.products.draft_record(draft["draft_id"])
    assert saved["images"] == draft["images"]
    assert saved["sku_items"][0]["overrides"]["image_asset_id"] == replacement
    pool = context.products.load_product_from_index(product["product_id"], "")["source"]["image_pool"]
    generated = next(item for item in pool if item["id"] == replacement)
    assert generated["derived_from_id"] == "red" and generated["target_language"] == draft["language"]


def test_automatic_image_preparation_checks_endpoint_before_creating_job(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    config = context.config.load_app_config()
    config["ai_models"].insert(0, local_config()["ai_models"][0])
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "canvas"}
    monkeypatch.setattr(context.config, "load_app_config", lambda: config)
    request = DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all", count=3)
    with pytest.raises(ImageDesktopRequired) as blocked:
        prepare_draft_images(request, context=context, operation_key="prepare")
    assert not context.image_batches.latest_preparation(draft["draft_id"])

    # 执行条件恢复后继续原范围，旧阻塞不占用或污染生成记录。
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "vision-test"}
    image_model(monkeypatch, raw)
    queued = prepare_draft_images(request, context=context, operation_key="prepare",
                                  handoff_fingerprint=blocked.value.fingerprint)
    assert queued.status == "queued"
    assert wait_result(queued).status == "generated"


def test_draft_images_prepare_runs_direct_not_in_python_and_hands_off_on_web(monkeypatch, app_dir):
    from pydantic_ai.messages import RetryPromptPart

    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    config = context.config.load_app_config()
    config["ai_models"].insert(0, local_config()["ai_models"][0])
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "canvas"}
    monkeypatch.setattr(context.config, "load_app_config", lambda: config)
    retries = []

    async def chat_model(messages, info):
        instructions = info.instructions or ""
        assert "本次操作没有可用的本机执行器" not in instructions
        tools = {tool.name for tool in info.function_tools}
        script_errors = [p for m in messages for p in m.parts if isinstance(p, RetryPromptPart)]
        if "draft_images_prepare" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_images_prepare"]}', tool_call_id="find")}
        elif not script_errors:
            assert "async def draft_images_prepare(" not in instructions
            yield {0: DeltaToolCall(
                name="run_code",
                json_args=json.dumps({"code": f"await draft_images_prepare(draft_id={draft['draft_id']!r}, decision='auto')"}),
                tool_call_id="bad-script",
            )}
        elif not business_returns(messages):
            retries.extend(script_errors)
            yield {0: DeltaToolCall(
                name="draft_images_prepare",
                json_args=json.dumps({"draft_id": draft["draft_id"], "scope": "all", "decision": "auto"}),
                tool_call_id="prep-direct",
            )}
        else:
            yield "请在图片操作提示处点击“在桌面继续”。"

    ui = service(app_dir, FunctionModel(stream_function=chat_model), build_global_chat_toolset(context))
    chunks = []
    asyncio.run(ui.prepare_run(body("准备草稿套图", target_draft_ids=[draft["draft_id"]])).stream(chunks.append))
    assert retries and "draft_images_prepare" in str(retries[-1].content)
    # 网页端无桌面时先进入 waiting_desktop（尚未返回失败给 AI）。
    pending_ui = ui.dump_ui_messages(CONVERSATION)
    assert [row["kind"] for row in pending_ui["pending_tool_calls"]] == ["desktop"]
    assert not business_returns(ui.chat_service.trusted_history(CONVERSATION))
    # 等待超时后结算失败并恢复 AI，仍附带可手动「在桌面继续」的引用。
    resumed = Event()
    orig_finish = ui.finish_claims
    def track_finish(cid, status, error_code=""):
        orig_finish(cid, status, error_code)
        if cid == CONVERSATION:
            resumed.set()
    monkeypatch.setattr(ui, "finish_claims", track_finish)
    worker = AgentJobService(ui_service=ui, job_readers={}, desktop_wait_seconds=0.0)
    try:
        worker.scan()
        assert resumed.wait(5)
    finally:
        worker.close()
    ui_messages = ui.dump_ui_messages(CONVERSATION)["messages"]
    direct_parts = [
        part for message in ui_messages for part in message.get("parts", [])
        if part.get("toolCallId") == "prep-direct"
    ]
    assert len(direct_parts) == 1
    assert direct_parts[0]["output"]["error"]["code"] == "IMAGE_DESKTOP_REQUIRED"
    action = direct_parts[0]["output"]["error"]["details"]["desktop_image_action"]
    assert action == {"conversation_id": CONVERSATION, "tool_call_id": "prep-direct"}
    # 桌面恢复继续同一草稿套图操作。
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "vision-test"}
    image_model(monkeypatch, raw)
    key = context.desktop_connections.connect()["connection_id"]
    with bind_desktop_connection(key):
        resumed_op, status = continue_image_operation(action)
    assert status == 200 and resumed_op["image_preparation"]["status"] == "queued"
    assert wait_result(DraftImagesPrepareResult.model_validate(resumed_op["image_preparation"])).status == "generated"


def test_web_chat_draft_images_prepare_delegates_silently_when_desktop_online(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    config = context.config.load_app_config()
    config["ai_models"].insert(0, local_config()["ai_models"][0])
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "canvas"}
    monkeypatch.setattr(context.config, "load_app_config", lambda: config)
    broker = context.desktop_connections
    key = broker.connect()["connection_id"]
    seen_returns = []

    async def chat_model(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "draft_images_prepare" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_images_prepare"]}', tool_call_id="find")}
        elif not returns:
            yield {0: DeltaToolCall(
                name="draft_images_prepare",
                json_args=json.dumps({"draft_id": draft["draft_id"], "scope": "all", "decision": "auto", "count": 1}),
                tool_call_id="prep-online",
            )}
        else:
            seen_returns.append(returns[-1].content)
            yield "套图已提交后台生成。"

    ui = service(app_dir, FunctionModel(stream_function=chat_model), build_global_chat_toolset(context))
    chunks = []
    asyncio.run(ui.prepare_run(body("准备草稿套图", target_draft_ids=[draft["draft_id"]])).stream(chunks.append))
    assert seen_returns and seen_returns[0]["status"] == "queued"
    assert b"IMAGE_DESKTOP_REQUIRED" not in b"".join(chunks)
    assert not ui.call_store.pending(CONVERSATION)
    # 桌面端实际收到委派的 canvas.check 调用（证明后台批次线程继承了委派连接）。
    check_calls = broker.poll(key, wait_seconds=2)["calls"]
    assert any(call["operation"] == "canvas.check" for call in check_calls)
    broker.disconnect(key)


def test_web_chat_draft_images_prepare_auto_launches_desktop_and_resumes_without_error(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    config = context.config.load_app_config()
    config["ai_models"].insert(0, local_config()["ai_models"][0])
    config["ai_use_case_bindings"]["image.translate"] = {"model_id": "canvas"}
    monkeypatch.setattr(context.config, "load_app_config", lambda: config)
    seen_returns = []

    async def chat_model(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "draft_images_prepare" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["draft_images_prepare"]}', tool_call_id="find")}
        elif not returns:
            yield {0: DeltaToolCall(
                name="draft_images_prepare",
                json_args=json.dumps({"draft_id": draft["draft_id"], "scope": "all", "decision": "auto", "count": 1}),
                tool_call_id="prep-launch",
            )}
        else:
            seen_returns.append(returns[-1].content)
            yield "桌面端已启动并提交套图。"

    ui = service(app_dir, FunctionModel(stream_function=chat_model), build_global_chat_toolset(context))
    asyncio.run(ui.prepare_run(body("准备草稿套图", target_draft_ids=[draft["draft_id"]])).stream(lambda _: None))
    assert not seen_returns
    assert [row["kind"] for row in ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"]] == ["desktop"]

    # 桌面端被唤起并建立连接，通过 desktop-resume 绑定连接；随后后台执行并无报错恢复 AI。
    broker = context.desktop_connections
    key = broker.connect()["connection_id"]
    with bind_desktop_connection(key):
        bound = ui.resolve_desktop_calls(CONVERSATION, "bind", call_ids=["prep-launch"])
    assert bound["bound"] == 1
    resumed = Event()
    orig_finish = ui.finish_claims
    def track_finish(cid, status, error_code=""):
        orig_finish(cid, status, error_code)
        if cid == CONVERSATION:
            resumed.set()
    monkeypatch.setattr(ui, "finish_claims", track_finish)
    worker = AgentJobService(ui_service=ui, job_readers={})
    try:
        for row in ui.call_store.work():
            worker.execute_or_reconcile(row)
        worker.scan()
        assert resumed.wait(5)
    finally:
        worker.close()
    assert seen_returns and seen_returns[0]["status"] == "queued"
    check_calls = broker.poll(key, wait_seconds=2)["calls"]
    assert any(call["operation"] == "canvas.check" for call in check_calls)
    broker.disconnect(key)


def test_web_chat_collect_delegates_online_and_auto_launches_offline(monkeypatch, app_dir):
    from erp_web.runtime_units import source_collect_workflows
    from erp_web.services.desktop_connection_service import current_desktop_connection

    context = get_context()
    observed_connections = []
    target_url = "https://detail.1688.com/offer/778899.html"

    def fake_browser_collect(product_url, **kwargs):
        conn = current_desktop_connection()
        observed_connections.append(conn)
        assert conn, "浏览器采集必须绑定桌面连接"
        return {
            "ok": True,
            "product": {"product_id": "prod_1688_demo", "name": "测试 1688 商品", "source": {"title": "测试 1688 商品"}},
            "diagnostics": {"success": True},
            "message": "采集成功",
            "productsIndex": [],
        }

    monkeypatch.setattr(source_collect_workflows, "collect_browser_url", fake_browser_collect)

    # 1. 在线桌面存在时，网页端 AI 采集直接静默代执行。
    broker = context.desktop_connections
    key1 = broker.connect()["connection_id"]
    toolset = build_global_chat_toolset(context)
    assert all(toolset.get(name).direct_only for name in ("collect_1688", "source_collect", "collect_batch"))
    online_returns = []

    async def collect_model_online(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "collect_1688" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["collect_1688"]}', tool_call_id="find-c1")}
        elif not returns:
            yield {0: DeltaToolCall(name="collect_1688", json_args=json.dumps({"url": target_url}), tool_call_id="col-1")}
        else:
            online_returns.append(returns[-1].content)
            yield "已完成 1688 采集。"

    ui1 = service(app_dir, FunctionModel(stream_function=collect_model_online), toolset)
    asyncio.run(ui1.prepare_run(body("采集这个 1688 链接")).stream(lambda _: None))
    assert observed_connections == [key1]
    assert online_returns and online_returns[0]["ok"] is True
    assert online_returns[0]["product"]["product_id"] == "prod_1688_demo"
    broker.disconnect(key1)

    # 2. 桌面离线时，网页端 AI 采集暂停为 waiting_desktop；桌面随后上线，scan 自动认领执行并无错恢复 AI。
    conv2 = "conversation_global_chat_" + "2" * 32
    auto_returns = []

    async def collect_model_auto(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "source_collect" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["source_collect"]}', tool_call_id="find-c2")}
        elif not returns:
            yield {0: DeltaToolCall(name="source_collect", json_args=json.dumps({"url": target_url, "mode": "browser"}), tool_call_id="col-2")}
        else:
            auto_returns.append(returns[-1].content)
            yield "已启动桌面端并采集成功。"

    ui2 = service(app_dir, FunctionModel(stream_function=collect_model_auto), build_global_chat_toolset(context))
    asyncio.run(ui2.prepare_run(body("浏览器采集这个链接", message_id="user-2", id=conv2)).stream(lambda _: None))
    assert not auto_returns
    assert [row["kind"] for row in ui2.dump_ui_messages(conv2)["pending_tool_calls"]] == ["desktop"]

    key2 = broker.connect()["connection_id"]
    resumed2 = Event()
    orig_finish2 = ui2.finish_claims
    def track_finish2(cid, status, error_code=""):
        orig_finish2(cid, status, error_code)
        if cid == conv2:
            resumed2.set()
    monkeypatch.setattr(ui2, "finish_claims", track_finish2)
    worker2 = AgentJobService(ui_service=ui2, job_readers={})
    try:
        worker2.scan()
        for future in list(worker2.futures.values()):
            future.result(timeout=5)
        worker2.scan()
        assert resumed2.wait(5)
    finally:
        worker2.close()
    assert observed_connections[-1] == key2
    assert auto_returns and auto_returns[0]["ok"] is True
    assert auto_returns[0]["product_id"] == "prod_1688_demo"
    broker.disconnect(key2)

    # 3. 桌面启动失败/取消时，将失败原因返回给 AI；且未携带桌面头时 bind 被拒绝。
    conv3 = "conversation_global_chat_" + "3" * 32
    fail_returns = []

    async def collect_model_fail(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "source_collect" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["source_collect"]}', tool_call_id="find-c3")}
        elif not returns:
            yield {0: DeltaToolCall(name="source_collect", json_args=json.dumps({"url": target_url, "mode": "browser"}), tool_call_id="col-3")}
        else:
            fail_returns.append(returns[-1].content)
            yield "桌面端未能启动，采集未完成。"

    ui3 = service(app_dir, FunctionModel(stream_function=collect_model_fail), build_global_chat_toolset(context))
    asyncio.run(ui3.prepare_run(body("采集这个链接", message_id="user-3", id=conv3)).stream(lambda _: None))
    assert [row["kind"] for row in ui3.dump_ui_messages(conv3)["pending_tool_calls"]] == ["desktop"]
    from erp_web.services.chat_conversation_service import ChatConversationError
    with pytest.raises(ChatConversationError) as bind_err:
        ui3.resolve_desktop_calls(conv3, "bind", call_ids=["col-3"])
    assert bind_err.value.code == "DESKTOP_UNAVAILABLE"
    resumed3 = Event()
    orig_finish3 = ui3.finish_claims
    def track_finish3(cid, status, error_code=""):
        orig_finish3(cid, status, error_code)
        if cid == conv3:
            resumed3.set()
    monkeypatch.setattr(ui3, "finish_claims", track_finish3)
    assert ui3.resolve_desktop_calls(conv3, "fail", call_ids=["col-3"], reason="桌面端启动失败。")["failed"] == 1
    worker3 = AgentJobService(ui_service=ui3, job_readers={})
    try:
        worker3.scan()
        assert resumed3.wait(5)
    finally:
        worker3.close()
    assert fail_returns and fail_returns[0]["ok"] is False
    assert fail_returns[0]["error"]["code"] == "DESKTOP_UNAVAILABLE"
    assert "桌面端启动失败" in fail_returns[0]["error"]["message"]

    # 4. 非网页渠道（无 web_input，如微信）且无在线桌面时，不进入 waiting_desktop，直接报错返回给 AI。
    conv4 = "conversation_global_chat_" + "4" * 32
    wechat_returns = []

    async def collect_model_wechat(messages, info):
        tools = {tool.name for tool in info.function_tools}
        returns = business_returns(messages)
        if "collect_1688" not in tools:
            yield {0: DeltaToolCall(name="search_tools", json_args='{"queries":["collect_1688"]}', tool_call_id="find-c4")}
        elif not returns:
            yield {0: DeltaToolCall(name="collect_1688", json_args=json.dumps({"url": target_url}), tool_call_id="col-4")}
        else:
            wechat_returns.append(returns[-1].content)
            yield "当前无法执行桌面采集。"

    # 还原真实 collect_browser_url 触发真实的 DesktopUnavailable。
    monkeypatch.undo()
    ui4 = service(app_dir, FunctionModel(stream_function=collect_model_wechat), build_global_chat_toolset(context))
    run4 = ui4.accept_text(conv4, "wechat-msg-1", "帮我采集 1688 链接")
    asyncio.run(run4.stream(lambda _: None))
    assert not ui4.call_store.pending(conv4)
    assert wechat_returns and wechat_returns[0]["ok"] is False
    assert wechat_returns[0]["error"]["code"] == "DESKTOP_UNAVAILABLE"
