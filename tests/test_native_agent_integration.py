"""生产装配的原生对话、审批、并发和持久边界验收。"""

import asyncio
import json
import threading
import time

import pytest

from pydantic_ai.messages import RetryPromptPart, TextPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel, DeltaToolCall
from pydantic_ai.models.test import TestModel

from erp_web.services.ai_tool_registry import AiToolSet
from erp_web.services.global_agent_chat_service import GlobalAgentChatService
from erp_web.services.vercel_ai_ui_service import VercelAiUiService
from erp_web.services.ai_chat_run_registry import AiChatRunRegistry
from erp_web.services.approval_session import ApprovalSession
from erp_web.stores.ai_chat_turn_claim_store import AiChatTurnClaimStore
from erp_web.stores.agent_call_store import AgentCallStore
from tests.ai_code_mode_helpers import python_call, business_returns, available_python_functions
from tests.test_ai_agent_stream_session import _factory
from erp_web.schemas.ai_tools import AiToolDefinition, ToolApprovalSnapshot
from erp_web.services.ai_tool_registry import (
    AiToolBinding,
    deadline_aware_tool_executor,
)
from erp_web.services.agent_job_service import AgentJobService
from erp_web.services.vercel_ai_ui_service import (
    AcceptedChatInput,
    VercelUiProtocolError,
)


def binding(name, executor, *, approval=False, external=False, write=False):
    definition = AiToolDefinition(
        name=name,
        version="1",
        description="隔离验收工具",
        required_permission="product.read",
        input_schema={
            "type": "object",
            "properties": {"draft_id": {"type": "string"}},
            "required": ["draft_id"],
            "additionalProperties": False,
        },
        output_schema={"type": "object"},
        side_effect="write" if write else "none",
        approval_required=approval,
        idempotency="required" if write else "none",
        idempotency_keys=("operation_key",) if write else (),
        execution_mode="persistent_job" if external else "sync",
        recovery_policy="idempotent",
    )
    return AiToolBinding(
        definition,
        deadline_aware_tool_executor(executor),
        (
            lambda args: ToolApprovalSnapshot(
                summary="执行 " + args["draft_id"], canonical_payload=args
            )
        )
        if approval
        else None,
    )


def tools(*items):
    return AiToolSet("global.chat", {item.definition.name: item for item in items})


CONVERSATION = "conversation_global_chat_" + "9" * 32


def body(text="准备草稿", message_id="user-1", **extra):
    return json.dumps(
        {
            "id": CONVERSATION,
            "trigger": "submit-message",
            "messages": [
                {
                    "id": message_id,
                    "role": "user",
                    "parts": [{"type": "text", "text": text}],
                }
            ],
            **extra,
        }
    ).encode()


def service(tmp_path, model, toolset=None):
    factory, messages = _factory(tmp_path, model)
    calls = AgentCallStore(messages.db)
    chat = GlobalAgentChatService(
        app_dir=tmp_path,
        app_config={},
        message_store=messages,
        toolset=toolset or AiToolSet.bind("global.chat", [], {}),
        factory=factory,
        call_store=calls,
    )
    return VercelAiUiService(
        chat_service=chat,
        claim_store=AiChatTurnClaimStore(messages.db),
        run_registry=AiChatRunRegistry(),
        call_store=calls,
        approval_session=ApprovalSession("test-token"),
    )


def test_chat_inbox_canonical_history_and_official_stream(tmp_path):
    ui = service(tmp_path, TestModel(custom_output_text="完成", call_tools=[]))
    for number in (1, 2):
        run = ui.prepare_run(body(f"第{number}轮", f"u{number}"))
        chunks = []
        asyncio.run(run.stream(chunks.append))
        assert b'"type":"finish"' in b"".join(chunks)
    history = ui.chat_service.trusted_history(CONVERSATION)
    texts = [
        p.content for m in history for p in m.parts if isinstance(p, UserPromptPart)
    ]
    assert texts == ["第1轮", "第2轮"]
    assert ui.call_store.inbox(CONVERSATION) == []
    assert not ui.run_registry.is_active(CONVERSATION)


def test_task_opening_streams_before_business_tool_executes(tmp_path):
    opening = "我会核对所选草稿的库存，列出缺货的 SKU。"
    outcome = "所选草稿没有缺货的 SKU。"
    events = []
    opening_seen = threading.Event()

    async def model(messages, info):
        if business_returns(messages):
            yield outcome
            return
        assert "在第一个工具调用" in info.instructions
        yield opening
        yield {0: DeltaToolCall(name="read_stock", json_args='{"draft_id":"draft-a"}',
                                tool_call_id="read-once")}

    def read_stock(args, ctx):
        assert opening_seen.wait(3), "工具执行前应已流式收到开场说明"
        events.append("执行库存查询")
        return {"out_of_stock": []}

    def observe(chunk):
        for line in chunk.decode().splitlines():
            if line.startswith("data: {"):
                frame = json.loads(line.removeprefix("data: "))
                if frame["type"] == "text-delta":
                    events.append(frame["delta"])
                    if opening in "".join(events):
                        opening_seen.set()

    ui = service(tmp_path, FunctionModel(stream_function=model), tools(binding("read_stock", read_stock)))
    asyncio.run(ui.prepare_run(body("帮我看看这个草稿哪些 SKU 缺货")).stream(observe))
    assert "".join(events) == opening + "执行库存查询" + outcome


def test_input_leaves_queue_before_model_replies(tmp_path):
    async def model(messages, info):
        snapshot = ui.dump_ui_messages(CONVERSATION)
        assert snapshot["run_active"]
        assert snapshot["received_messages"] == []
        assert any(part.get("text") == "没完成的工作重试"
                   for msg in snapshot["messages"] for part in msg["parts"])
        yield "完成"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    run = ui.prepare_run(body("没完成的工作重试", "retry-1"))
    assert ui.dump_ui_messages(CONVERSATION)["received_messages"] == [
        {"message_id": "retry-1", "status": "received", "text": "没完成的工作重试"}
    ]
    chunks = []
    asyncio.run(run.stream(chunks.append))
    assert ui.claim_store.find_for_conversation(CONVERSATION).status == "completed"


def test_multiple_external_calls_commit_before_dispatch_and_resume_with_more_tools(
    tmp_path,
):
    executed = []

    async def model(messages, info):
        results = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        if not results:
            yield {
                i: DeltaToolCall(
                    name="prepare",
                    json_args=json.dumps({"draft_id": str(i)}),
                    tool_call_id=f"job-{i}",
                )
                for i in range(2)
            }
        elif len(results) == 2:
            yield {
                0: python_call(
                    name="read_latest",
                    json_args='{"draft_id":"0"}',
                    tool_call_id="read-1",
                )
            }
        else:
            yield "两个草稿已处理并回读"

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "prepare",
                lambda args, ctx: (
                    executed.append(args["draft_id"]) or {"draft_id": args["draft_id"]}
                ),
                write=True,
                external=True,
            ),
            binding("read_latest", lambda args, ctx: {"verified": True}),
        ),
    )
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    pending = ui.call_store.pending(CONVERSATION)
    assert pending and len(pending[0].calls) == 2
    assert executed == []
    assert ui.chat_service.message_store.get_version(CONVERSATION) > 0
    worker = AgentJobService(ui_service=ui, job_readers={})
    try:
        for row in ui.call_store.work():
            worker.execute_or_reconcile(row)
        worker.scan()
        for _ in range(100):
            if not ui.run_registry.is_active(CONVERSATION):
                break
            time.sleep(0.01)
        assert executed == ["0", "1"]
        assert ui.call_store.pending(CONVERSATION) is None
        assert "两个草稿已处理" in json.dumps(
            ui.dump_ui_messages(CONVERSATION), ensure_ascii=False
        )
    finally:
        worker.close()


def test_native_approval_validates_server_call_and_mixed_decisions(tmp_path):
    executed = []

    async def model(messages, info):
        results = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        if not results:
            yield {
                i: DeltaToolCall(
                    name="publish",
                    json_args=json.dumps({"draft_id": str(i)}),
                    tool_call_id=f"approve-{i}",
                )
                for i in range(2)
            }
        else:
            yield "已按批准范围执行"

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "publish",
                lambda args, ctx: executed.append(args["draft_id"]) or {"ok": True},
                approval=True,
                write=True,
            )
        ),
    )
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    assert executed == []
    ui_messages = ui.dump_ui_messages(CONVERSATION)["messages"]
    parts = [
        p
        for m in ui_messages
        for p in m["parts"]
        if p.get("state") == "approval-requested"
    ]
    assert len(parts) == 2
    for i, p in enumerate(parts):
        p["state"] = "approval-responded"
        p["approval"]["approved"] = i == 0
    request = json.dumps(
        {
            "id": CONVERSATION,
            "trigger": "submit-message",
            "messages": [{"id": "decisions", "role": "assistant", "parts": parts}],
        }
    ).encode()
    with pytest.raises(VercelUiProtocolError):
        ui.prepare_run(request)
    tampered = json.loads(request)
    tampered["messages"][0]["parts"][0]["input"]["draft_id"] = "outside"
    with pytest.raises(VercelUiProtocolError):
        ui.prepare_run(json.dumps(tampered).encode(), approval_token="test-token")
    asyncio.run(
        ui.prepare_run(request, approval_token="test-token").stream(lambda _: None)
    )
    assert executed == ["0"]


def test_running_user_correction_is_received_before_next_write(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    writes = []

    def slow(args, ctx):
        entered.set()
        release.wait(3)
        return {"ok": True}

    async def model(messages, info):
        results = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        texts = [
            p.content
            for m in messages
            for p in m.parts
            if isinstance(p, UserPromptPart)
        ]
        if "改为只读" in texts:
            yield "改为只读查询"
        elif not results:
            yield {0: DeltaToolCall(
                name="run_code", json_args=json.dumps({
                    "code": "await slow(draft_id='a')\nawait write(draft_id='a')",
                }), tool_call_id="slow-then-write",
            )}
        else:
            yield {
                0: python_call(
                    name="write", json_args='{"draft_id":"a"}', tool_call_id="write"
                )
            }

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding("slow", slow),
            binding(
                "write", lambda args, ctx: writes.append(1) or {"ok": True}, write=True
            ),
        ),
    )
    run = ui.prepare_run(body())
    thread = threading.Thread(target=lambda: asyncio.run(run.stream(lambda _: None)))
    thread.start()
    assert entered.wait(2)
    receipt = ui.prepare_run(body("改为只读", "correction"))
    assert isinstance(receipt, AcceptedChatInput)
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert writes == []
    texts = [
        p.content
        for m in ui.chat_service.trusted_history(CONVERSATION)
        for p in m.parts
        if isinstance(p, UserPromptPart)
    ]
    assert texts == ["准备草稿", "改为只读"]


def test_partial_approvals_are_idempotent_and_wait_for_all_native_decisions(tmp_path):
    executed = []

    async def model(messages, info):
        if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            yield {
                i: DeltaToolCall(
                    name="delete",
                    json_args=json.dumps({"draft_id": str(i)}),
                    tool_call_id=f"delete-{i}",
                )
                for i in range(2)
            }
        else:
            yield "已完成批准的操作"

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "delete",
                lambda args, ctx: executed.append(args["draft_id"]) or {},
                approval=True,
                write=True,
            )
        ),
    )
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    parts = [
        p
        for m in ui.dump_ui_messages(CONVERSATION)["messages"]
        for p in m["parts"]
        if p.get("state") == "approval-requested"
    ]

    def decision(part, approved):
        part["state"] = "approval-responded"
        part["approval"]["approved"] = approved
        return json.dumps(
            {
                "id": CONVERSATION,
                "trigger": "submit-message",
                "messages": [{"id": "approval", "role": "assistant", "parts": [part]}],
            }
        ).encode()

    first = decision(parts[0], True)
    assert isinstance(
        ui.prepare_run(first, approval_token="test-token"), AcceptedChatInput
    )
    assert isinstance(
        ui.prepare_run(first, approval_token="test-token"), AcceptedChatInput
    )
    assert executed == []
    assert len(ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"]) == 1
    asyncio.run(
        ui.prepare_run(decision(parts[1], False), approval_token="test-token").stream(
            lambda _: None
        )
    )
    assert executed == ["0"]


def test_new_request_after_cancel_keeps_code_defined_tools(tmp_path):
    """取消后新运行仍有代码允许的写工具，取消不改变权限。"""
    executed = []
    observations = []

    async def model(messages, info):
        latest = [p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart)][-1]
        names = [tool.name for tool in info.function_tools]
        observations.append((latest, names))
        if any(isinstance(p, ToolReturnPart) and p.tool_name == "product_attributes_update"
                 for p in business_returns(messages)):
            yield "公共属性已处理"
        else:
            assert "async def product_attributes_update" in available_python_functions(info)
            yield {0: python_call(name="product_attributes_update", json_args='{"draft_id":"draft-1"}', tool_call_id="fill-after-cancel")}

    ui = service(tmp_path, FunctionModel(stream_function=model), tools(binding(
        "product_attributes_update", lambda args, ctx: executed.append(args["draft_id"]) or {"ok": True}, write=True)))
    ui.cancel_run(CONVERSATION, "cancel")
    asyncio.run(ui.prepare_run(body("继续填写公共属性", "continue")).stream(lambda _: None))
    assert observations[-1][0] == "继续填写公共属性"
    assert executed == ["draft-1"]


def test_followup_keeps_code_defined_tools_while_model_selects_operation(tmp_path):
    """公共属性切换到 SKU 时，工具列表不变，模型按完整上下文选择操作。"""
    executed = []
    observations = []

    async def model(messages, info):
        latest = [p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart)][-1]
        expected = {"填写公共属性": "product_attributes_update", "填写全部 SKU": "draft_sku_attributes_update"}[latest]
        names = {tool.name for tool in info.function_tools}
        observations.append((latest, names))
        assert names == {"run_code", "product_attributes_update", "draft_sku_attributes_update", "request_user_input"}
        assert "async def product_attributes_update" in available_python_functions(info)
        assert "async def draft_sku_attributes_update" in available_python_functions(info)
        if any(isinstance(p, ToolReturnPart) and p.tool_name == expected for p in business_returns(messages)):
            yield "已处理"
        else:
            yield {0: python_call(name=expected, json_args='{"draft_id":"draft-1"}', tool_call_id=expected)}

    ui = service(tmp_path, FunctionModel(stream_function=model), tools(*[
        binding(name, lambda args, ctx, name=name: executed.append(name) or {}, write=True)
        for name in ("product_attributes_update", "draft_sku_attributes_update")]))
    for index, text in enumerate(("填写公共属性", "填写全部 SKU")):
        asyncio.run(ui.prepare_run(body(text, f"scope-{index}")).stream(lambda _: None))
    assert executed == ["product_attributes_update", "draft_sku_attributes_update"], observations


def test_failed_call_evidence_is_preserved_for_followup_without_business_reads(tmp_path):
    """原生未知工具拒绝保持在下一轮模型上下文中，无须查询才能知道该调用未执行。"""
    executed = []
    observed = []

    async def model(messages, info):
        latest = [p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart)][-1]
        observed.append(latest)
        failures = [p for m in messages for p in m.parts if isinstance(p, RetryPromptPart)]
        if not failures:
            yield {0: DeltaToolCall(name="unavailable_write", json_args='{"draft_id":"draft-1"}', tool_call_id="failed-write")}
        else:
            assert failures[-1].tool_call_id == "failed-write"
            assert "Unknown tool name" in str(failures[-1].content)
            yield "没有写入：刚才的工具调用在执行前被拒绝，此后没有成功写入。"

    ui = service(tmp_path, FunctionModel(stream_function=model), tools(
        binding("read", lambda args, ctx: executed.append("read") or {}),
        binding("write", lambda args, ctx: executed.append("write") or {}, write=True),
    ))
    for text, identifier in [("应用尺寸", "write"), ("你没有把尺寸写入草稿吗", "followup")]:
        asyncio.run(ui.prepare_run(body(text, identifier)).stream(lambda _: None))
    assert executed == []
    assert observed == ["应用尺寸", "应用尺寸", "你没有把尺寸写入草稿吗"]


def test_pending_user_questions_are_scoped_and_resume_with_actual_answers(tmp_path):
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
            texts = [part.content for message in messages for part in message.parts if isinstance(part, UserPromptPart)]
            assert texts[-2:] == ["蓝色", "20"]
            yield "已收到颜色和数量。"
            return
        assert "request_user_input" in {tool.name for tool in info.function_tools}
        yield {i: DeltaToolCall(name="request_user_input", json_args=json.dumps(
            {"title": title, "question": "请填写" + title, "options": options}), tool_call_id=str(i))
            for i, (title, options) in enumerate([("数量", []), ("颜色", ["蓝色", "红色"])])}

    ui = service(tmp_path, FunctionModel(stream_function=model))
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    def pending():
        return ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"]

    assert [(c["title"], c["kind"]) for c in pending()] == [("数量", "input"), ("颜色", "input")]
    assert not ui.call_store.work()
    other = "conversation_global_chat_" + "b" * 32
    with pytest.raises(VercelUiProtocolError, match="已处理或已失效"):
        ui.prepare_run(body("其他任务的答复", "wrong-scope", id=other, answer_to="0"))
    assert not ui.claim_store.get(other, "wrong-scope")
    assert pending()[1]["options"] == ["蓝色", "红色"]
    ui.prepare_run(body("蓝色", "color", answer_to="1"))
    assert [c["title"] for c in pending()] == ["数量"]
    assert not ui.call_store.inbox(CONVERSATION)
    assert ui.call_store.pending(CONVERSATION)[1].calls["1"]["answer"] == "蓝色"
    with pytest.raises(VercelUiProtocolError, match="已处理或已失效"):
        ui.prepare_run(body("红色", "late", answer_to="1"))
    assert not ui.claim_store.get(CONVERSATION, "late")
    asyncio.run(ui.prepare_run(body("20", "quantity", answer_to="0")).stream(lambda _: None))
    snapshot = ui.dump_ui_messages(CONVERSATION)
    assert not snapshot["pending_tool_calls"]
    assert snapshot["messages"][-1]["parts"][-1]["text"] == "已收到颜色和数量。"


def test_answer_does_not_cancel_sibling_job_or_accept_its_result(tmp_path):
    executed = []
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
            yield "任务已完成"
            return
        yield {
            0: DeltaToolCall(name="request_user_input", json_args='{"title":"选择颜色","question":"要什么颜色？"}', tool_call_id="color"),
            1: DeltaToolCall(name="prepare", json_args='{"draft_id":"A"}', tool_call_id="job"),
        }

    ui = service(tmp_path, FunctionModel(stream_function=model), tools(binding(
        "prepare", lambda args, ctx: executed.append(args["draft_id"]) or {"ok": True}, external=True,
    )))
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    with pytest.raises(VercelUiProtocolError, match="已处理或已失效"):
        ui.prepare_run(body("冒充工具回执", "wrong", answer_to="job"))
    assert isinstance(ui.prepare_run(body("蓝色", "color-answer", answer_to="color")), AcceptedChatInput)
    assert [item["kind"] for item in ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"]] == ["external"]
    worker = AgentJobService(ui_service=ui, job_readers={})
    try:
        row, = ui.call_store.work()
        worker.execute_or_reconcile(row)
        assert executed == ["A"]
        worker.scan()
        for _ in range(100):
            if not ui.run_registry.is_active(CONVERSATION):
                break
            time.sleep(0.01)
        assert ui.dump_ui_messages(CONVERSATION)["messages"][-1]["parts"][-1]["text"] == "任务已完成"
    finally:
        worker.close()


def test_confirmation_keeps_tools_and_write_receipt_reaches_followup_model(tmp_path):
    """旧权限 metadata 不会再隐藏工具；“是”后可写，追问时模型获得完整写回执。"""
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from tests.ai_code_mode_helpers import discovering_tools
    from tests.test_draft_edit_capabilities import seed_draft

    app, draft_id = seed_draft()
    toolset = build_global_chat_toolset(app)
    product = app.db.load_product_model(app.products.draft_record(draft_id)['product_id'])
    arguments = {'product_id': product['product_id'], 'expected_updated_at': product['updated_at'], 'changes': [
        {'sku_id': f'sku-{i}', 'package_dimensions': {'length_cm': 13, 'width_cm': 10, 'height_cm': 5}} for i in range(2)]}
    requests = []

    @discovering_tools("product_sku_facts_update", "draft_sku_attributes_update")
    async def model(messages, info):
        # 可控模型只响应本用例的三条用户输入，不把原生工具发现通知当成用户追问。
        latest = [p.content for m in messages for p in m.parts
                  if isinstance(p, UserPromptPart) and p.content in {"重新读取草稿", "是", "你没有把尺寸写入草稿吗"}][-1]
        requests.append(latest)
        assert "async def product_sku_facts_update" in available_python_functions(info)
        assert "async def draft_sku_attributes_update" in available_python_functions(info)
        if latest == "重新读取草稿":
            yield "商品尺寸是 13 × 10 × 5 cm，是否应用到前两个 SKU？"
            return
        returns = business_returns(messages)
        if latest == "是" and not returns:
            assert any(isinstance(p, TextPart) and "13 × 10 × 5" in p.content for m in messages for p in m.parts)
            yield {0: python_call(name="product_sku_facts_update", json_args=json.dumps(arguments), tool_call_id="package-write")}
        else:
            receipt = returns[-1]
            assert receipt.tool_name == "product_sku_facts_update"
            assert receipt.content["changed_count"] == 2
            assert receipt.content["sku_ids"] == ["sku-0", "sku-1"]
            yield "已将 13 × 10 × 5 cm 写入两个指定 SKU，重量未修改。"

    ui = service(tmp_path, FunctionModel(stream_function=model), toolset)
    asyncio.run(ui.prepare_run(body("重新读取草稿", "read")).stream(lambda _: None))
    history = ui.chat_service.trusted_history(CONVERSATION)
    history[0].metadata = {**(history[0].metadata or {}), "allowed_write_tools": []}
    ui.chat_service.message_store.save(CONVERSATION, history)
    for text, identifier in [("是", "confirmation"), ("你没有把尺寸写入草稿吗", "followup")]:
        asyncio.run(ui.prepare_run(body(text, identifier, target_draft_ids=[draft_id])).stream(lambda _: None))
    assert requests == ["重新读取草稿", "是", "是", "你没有把尺寸写入草稿吗"]
    history = ui.chat_service.trusted_history(CONVERSATION)
    assert [p.tool_name for p in business_returns(history)] == ["product_sku_facts_update"]
    assert app.db.load_product_model(product["product_id"])["sku_items"][0]["package_dimensions"]["length_cm"] == "13.0"
