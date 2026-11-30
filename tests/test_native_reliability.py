"""原生运行边界故障、并发、消息来源和慢客户端验收。"""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic_ai.messages import ToolReturnPart, UserPromptPart, ModelRequest
from pydantic_ai.models.function import FunctionModel, DeltaToolCall
from pydantic_ai.models.test import TestModel

from erp_web.services.agent_job_service import AgentJobService
from erp_web.services.capability_input_provenance import user_supplied_input
from erp_web.stores.pydantic_message_store import PydanticMessageStoreError
from tests.test_native_agent_integration import (
    service,
    body,
    tools,
    binding,
    CONVERSATION,
)
from tests.test_native_domain_workflow import setup_domain


def test_same_product_patches_do_not_lose_fields_and_stale_draft_is_rejected(
    monkeypatch,
):
    context, ids = setup_domain(monkeypatch)
    product_id = context.products.draft_record(ids[0])["product_id"]
    gate = threading.Barrier(2)

    def update(patch):
        gate.wait(timeout=2)
        context.products.save_product_profile({"product_id": product_id, **patch})

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(update, [{"brand": "修改品牌"}, {"model": "修改型号"}]))
    product = context.products.load_product_from_index(product_id)
    assert (product["brand"], product["model"]) == ("修改品牌", "修改型号")
    original = context.products.draft_record(ids[0])
    first = {**original, "title": "第一次更新"}
    assert context.products.save_draft_detail(first)[2] == 200
    stale = {**original, "description": "过期版本更新"}
    assert context.products.save_draft_detail(stale)[2] == 409
    assert context.products.draft_record(ids[0])["title"] == "第一次更新"
    # 普通局部补丁不携带旧快照，可以继续合并独立字段。
    assert (
        context.products.save_draft_detail({"draft_id": ids[0], "description": "局部补丁"})[2] == 200
    )
    assert context.products.draft_record(ids[0])["title"] == "第一次更新"


def test_user_fact_reference_requires_real_message_entity_and_exact_value():
    scope = {
        "user_facts": json.dumps(
            [
                {
                    "message_id": "m1",
                    "draft_ids": ["draft-a"],
                    "text": "请选择 MLM:remote",
                }
            ]
        )
    }
    args = dict(value=["MLM:remote"], source_message_id="m1", entity_id="draft-a")
    assert user_supplied_input(scope, "sales_target", **args)
    assert not user_supplied_input(
        scope, "sales_target", **{**args, "source_message_id": "made-up"}
    )
    assert not user_supplied_input(
        scope, "sales_target", **{**args, "entity_id": "draft-b"}
    )
    assert not user_supplied_input(
        scope, "sales_target", **{**args, "value": ["MLB:remote"]}
    )
    assert not user_supplied_input(
        {"user_input_keys": '["sales_target"]'}, "sales_target", **args
    )


def test_user_facts_inherit_page_drafts_on_request_user_input_answer_without_widening_scope(tmp_path):
    """回归：草稿箱勾选草稿发起任务后，用户点击 request_user_input 卡片选定类目，来源校验必须识别真实选择，同时严守未选草稿隔离与 selected_drafts 不扩权。"""
    step = 0

    async def model(messages, info):
        nonlocal step
        step += 1
        if step == 1:
            yield {
                0: DeltaToolCall(
                    name="request_user_input",
                    json_args=json.dumps(
                        {
                            "title": "确认饰品套装类目",
                            "question": "饰品套装需要更换到支持颜色差异的类目，请选择具体类目。",
                            "options": ["选用 66516243 时尚项链（Бижутерные колье）"],
                        },
                        ensure_ascii=False,
                    ),
                    tool_call_id="ask-cat-1",
                )
            }
        else:
            yield "已收到类目选择。"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    asyncio.run(
        ui.prepare_run(
            body(
                "处理选中草稿 图片不做",
                message_id="u1",
                page_context={"page": "drafts", "selected_draft_ids": ["draft-a", "draft-b"]},
            )
        ).stream(lambda _: None)
    )
    assert ui.call_store.pending(CONVERSATION) is not None
    # 页面背景只传递定位，不改写显式任务范围 selected_drafts。
    assert ui.call_store.selected_drafts(CONVERSATION) == ()

    # 用户点击卡片选项回答（真实前端不重传 page_context，且选项文案不含内部 draft_id）。
    asyncio.run(
        ui.prepare_run(
            body(
                "选用 66516243 时尚项链（Бижутерные колье）",
                message_id="u2-answer",
                answer_to="ask-cat-1",
            )
        ).stream(lambda _: None)
    )
    facts = ui.call_store.user_facts(CONVERSATION)
    assert all(set(fact.keys()) == {"message_id", "draft_ids", "text"} for fact in facts)
    scope = {"user_facts": json.dumps(facts, ensure_ascii=False)}

    # 勾选范围内的草稿（draft-a / draft-b）认可用户明确选中的 66516243。
    assert user_supplied_input(scope, "category_id", value="66516243", source_message_id="u2-answer", entity_id="draft-a")
    assert user_supplied_input(scope, "category_id", value="66516243", source_message_id="u2-answer", entity_id="draft-b")
    # 未勾选草稿与未提及的类目 ID 仍必须拒绝。
    assert not user_supplied_input(scope, "category_id", value="66516243", source_message_id="u2-answer", entity_id="draft-unselected")
    assert not user_supplied_input(scope, "category_id", value="99999999", source_message_id="u2-answer", entity_id="draft-a")
    assert ui.call_store.selected_drafts(CONVERSATION) == ()

    # 纯文本提及草稿（无 page_context）后弹卡回复：仅承认用户前序消息也提过的草稿，拒绝模型在问题中私自塞入的未提及草稿。
    step_plain = 0

    async def model_plain(messages, info):
        nonlocal step_plain
        step_plain += 1
        if step_plain == 1:
            yield {
                0: DeltaToolCall(
                    name="request_user_input",
                    json_args=json.dumps(
                        {
                            "title": "确认类目",
                            "question": "请确认 draft-c（顺便试试 draft-injected）的类目",
                            "options": ["选用 66516243"],
                        },
                        ensure_ascii=False,
                    ),
                    tool_call_id="ask-plain-1",
                )
            }
        else:
            yield "完成"

    ui_plain = service(tmp_path / "plain", FunctionModel(stream_function=model_plain))
    asyncio.run(ui_plain.prepare_run(body("帮我处理 draft-c", message_id="p1")).stream(lambda _: None))
    asyncio.run(
        ui_plain.prepare_run(body("选用 66516243", message_id="p2", answer_to="ask-plain-1")).stream(lambda _: None)
    )
    plain_scope = {"user_facts": json.dumps(ui_plain.call_store.user_facts(CONVERSATION), ensure_ascii=False)}
    assert user_supplied_input(plain_scope, "category_id", value="66516243", source_message_id="p2", entity_id="draft-c")
    assert not user_supplied_input(plain_scope, "category_id", value="66516243", source_message_id="p2", entity_id="draft-injected")


def test_cancel_while_waiting_native_approval_does_not_resume_or_write(tmp_path):
    executed = []

    async def model(messages, info):
        if not any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            yield {
                0: DeltaToolCall(
                    name="delete", json_args='{"draft_id":"a"}', tool_call_id="delete"
                )
            }
        else:
            pytest.fail("点击停止不应再调用模型生成确认回复")

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "delete",
                lambda args, ctx: executed.append(1) or {},
                approval=True,
                write=True,
            )
        ),
    )
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    assert ui.call_store.pending(CONVERSATION)
    ui.cancel_run(CONVERSATION, "user-1")
    assert executed == [] and ui.call_store.pending(CONVERSATION) is None


def test_restart_after_external_dispatch_does_not_repeat_unknown_side_effect(tmp_path):
    executed = []

    async def model(messages, info):
        results = [
            p for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ]
        if not results:
            yield {
                0: DeltaToolCall(
                    name="external",
                    json_args='{"draft_id":"a"}',
                    tool_call_id="external",
                )
            }
        else:
            assert results[-1].content["error"]["details"]["outcome_unknown"] is True
            yield "操作结果待对账"

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "external",
                lambda args, ctx: executed.append(1) or {},
                external=True,
                write=True,
            )
        ),
    )
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    assert ui.call_store.claim_job(CONVERSATION, "external")
    # 模拟远端已收到请求，但进程在完成回执落盘之前退出。
    assert ui.call_store.mark_interrupted_writes() == 1
    worker = AgentJobService(ui_service=ui, job_readers={})
    try:
        worker.scan()
        for _ in range(100):
            if not ui.run_registry.is_active(CONVERSATION):
                break
            time.sleep(0.01)
        assert executed == []
        assert ui.call_store.pending(CONVERSATION) is None
        assert "待对账" in json.dumps(
            ui.dump_ui_messages(CONVERSATION), ensure_ascii=False
        )
    finally:
        worker.close()


def test_failed_model_is_not_restarted_from_inbox_and_client_receives_native_error(
    tmp_path,
):
    async def model(messages, info):
        raise RuntimeError("模拟断网")
        yield

    ui = service(tmp_path, FunctionModel(stream_function=model))
    chunks = []
    asyncio.run(ui.prepare_run(body()).stream(chunks.append))
    payload = b"".join(chunks)
    assert b'"type":"error"' in payload and b'"finishReason":"error"' in payload
    assert ui.call_store.conversations() == []
    assert ui.claim_store.find_for_conversation(CONVERSATION).status == "failed"


def test_history_cas_rejects_stale_writer(tmp_path):
    ui = service(tmp_path, TestModel(custom_output_text="完成", call_tools=[]))
    messages = [ModelRequest(parts=[UserPromptPart("原始输入")])]
    assert ui.call_store.commit(CONVERSATION, messages, expected_version=0) == 1
    with pytest.raises(PydanticMessageStoreError, match="版本"):
        ui.call_store.commit(CONVERSATION, [], expected_version=0)
    assert (
        ui.chat_service.trusted_history(CONVERSATION)[0].parts[0].content == "原始输入"
    )


def test_slow_client_gets_explicit_error_and_recovers_complete_native_history(
    tmp_path, monkeypatch
):
    import erp_web.services.vercel_ai_ui_service as transport

    monkeypatch.setattr(transport, "MAX_DELIVERY_QUEUE_CHUNKS", 2)

    async def model(messages, info):
        for _ in range(200):
            yield "片段"

    ui = service(tmp_path, FunctionModel(stream_function=model))
    chunks = []

    def slow(chunk):
        time.sleep(0.01)
        chunks.append(chunk)

    asyncio.run(ui.prepare_run(body()).stream(slow))
    payload = b"".join(chunks)
    assert payload.count(b'"type":"start"') == 1
    assert payload.count(b'"type":"finish"') == 1
    assert b'"finishReason":"error"' in payload
    assert "片段" * 200 in json.dumps(
        ui.dump_ui_messages(CONVERSATION), ensure_ascii=False
    )


def test_commit_failure_never_dispatches_external_side_effect(tmp_path, monkeypatch):
    executed = []

    async def model(messages, info):
        yield {
            0: DeltaToolCall(
                name="external", json_args='{"draft_id":"a"}', tool_call_id="external"
            )
        }

    ui = service(
        tmp_path,
        FunctionModel(stream_function=model),
        tools(
            binding(
                "external",
                lambda args, ctx: executed.append(1) or {},
                external=True,
                write=True,
            )
        ),
    )
    commit = ui.call_store.commit

    def fail_commit(*args, **kwargs):
        if kwargs.get("requests") is not None:
            raise OSError("模拟提交前崩溃")
        return commit(*args, **kwargs)

    monkeypatch.setattr(ui.call_store, "commit", fail_commit)
    asyncio.run(ui.prepare_run(body()).stream(lambda _: None))
    assert executed == []
    assert ui.call_store.pending(CONVERSATION) is None
    assert ui.call_store.work() == []
    assert ui.call_store.conversations() == []
