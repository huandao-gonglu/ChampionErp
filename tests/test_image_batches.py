"""图片批次并发、持久化和原生历史回归。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from dataclasses import replace
from types import SimpleNamespace
import base64

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.providers import Provider

from erp_web.context import get_context
from erp_web.schemas.image_batches import ImageBatch, ImageBatchItem
from erp_web.services.image_batch_service import run_image_batch
from erp_web.stores.image_batch_store import ImageBatchStore, utc_now
from erp_web.services import ai_direct_request_service, ai_model_probe_service
from erp_web.services.ai_pydantic_image_model import OpenAIImagesModel
from tests.test_ai_direct_request_service import _binding


def arguments(process, persist, count=6):
    context = get_context()
    return dict(store=context.image_batches,
                app_dir=context.paths.app_dir, product_id="p", prompt="翻译图片",
                sources=[{"id": str(i), "url": f"https://example.com/{i}.png"} for i in range(count)],
                process=process, persist=persist)


def test_three_parallel_items_queue_and_save_before_slowest_finishes():
    lock = Lock()
    entered = [Event() for _ in range(6)]
    release = [Event() for _ in range(6)]
    saved = [Event() for _ in range(6)]
    active = peak = 0

    def process(source):
        nonlocal active, peak
        index = int(source["id"])
        with lock:
            active += 1
            peak = max(peak, active)
        entered[index].set()
        assert release[index].wait(10)
        with lock:
            active -= 1
        if index == 2:
            raise RuntimeError("图片服务返回 502")
        return {"ok": True, "imagePoolItems": [{"id": str(index), "preview_url": f"/file?path={index}.png"}]}

    def persist(result):
        saved[int(result["imagePoolItems"][0]["id"])].set()

    args = arguments(process, persist)
    args["request_id"] = "batch-progress"
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_image_batch, **args)
        try:
            assert all(event.wait(5) for event in entered[:3])
            live = args["store"].get(args["request_id"]).snapshot()
            assert (live["running"], live["queued"], live["completed"]) == (3, 3, 0)
            release[1].set()
            assert saved[1].wait(5)
            assert entered[3].wait(5)
            assert not saved[0].is_set()
            live = args["store"].get(args["request_id"]).snapshot()
            assert live["items"][1]["status"] == "success"
            assert live["items"][0]["status"] == "running"
        finally:
            for event in release:
                event.set()
        result = future.result(timeout=10)
    assert peak == 3
    snapshot = result["image_batch"]
    assert (snapshot["success"], snapshot["failed"], snapshot["completed"]) == (5, 1, 6)
    assert snapshot["terminal"]
    assert [row["id"] for row in result["imagePoolItems"]] == ["0", "1", "3", "4", "5"]
    reopened = ImageBatchStore(args["store"].path).get(result["conversation_id"]).snapshot()
    assert reopened == snapshot
    assert get_context().pydantic_messages.get(result["conversation_id"]) is None


def test_save_failure_keeps_result_but_never_reports_success():
    def fail_save(result):
        raise RuntimeError("草稿保存冲突")
    result = run_image_batch(**arguments(
        lambda source: {"ok": True, "imagePoolItems": [{"preview_url": "/file?path=result.png"}]},
        fail_save, count=1,
    ))
    assert not result["ok"]
    item = result["image_batch"]["items"][0]
    assert item["status"] == "failed"
    assert item["result_urls"] == ["/file?path=result.png"]
    assert "保存冲突" in item["error"]


def test_parallel_batches_share_three_slots(monkeypatch):
    context = get_context()
    release = Event()
    first_started = Event()
    second_registered = Event()
    lock = Lock()
    active = peak = started = 0
    batch_ids = []
    create = context.image_batches.create

    def register(batch):
        create(batch)
        batch_ids.append(batch.conversation_id)
        if len(batch_ids) == 2:
            second_registered.set()

    monkeypatch.setattr(context.image_batches, "create", register)

    def process(source):
        nonlocal active, peak, started
        with lock:
            active += 1
            started += 1
            peak = max(peak, active)
            if started == 3:
                first_started.set()
        assert release.wait(10)
        with lock:
            active -= 1
        return {"ok": True, "imagePoolItems": [{"preview_url": "/file?path=result.png"}]}

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run_image_batch, **arguments(process, lambda result: None, count=3))
        second = None
        try:
            assert first_started.wait(5)
            second = pool.submit(run_image_batch, **arguments(process, lambda result: None, count=3))
            assert second_registered.wait(5)
            import time
            time.sleep(0.1)
            assert context.image_batches.get(batch_ids[1]).snapshot()["queued"] == 3
        finally:
            release.set()
        assert first.result(timeout=10)["image_batch"]["success"] == 3
        assert second.result(timeout=10)["image_batch"]["success"] == 3
    assert peak == 3


def test_restart_preserves_success_and_marks_unfinished_without_replay(tmp_path):
    store = ImageBatchStore(tmp_path / "batches.sqlite3")
    store.create(ImageBatch(conversation_id="c", product_id="p", prompt="编辑",
        created_at=utc_now(), updated_at=utc_now(), items=[
            ImageBatchItem(index=0, source_id="a", status="success", result_urls=["/file?path=a.png"]),
            ImageBatchItem(index=1, source_id="b", status="running"),
            ImageBatchItem(index=2, source_id="c"),
        ]))
    batch = ImageBatchStore(store.path).get("c").snapshot()
    assert batch["terminal"]
    assert batch["success"] == 1
    assert batch["items"][1]["outcome_unknown"]
    assert not batch["items"][2]["outcome_unknown"]


def test_terminal_unknown_releases_draft_and_preserves_uncertain_receipts(tmp_path):
    store = ImageBatchStore(tmp_path / "batches.sqlite3")
    first = ImageBatch(conversation_id="old", product_id="p", draft_id="d", prompt="翻译",
                       created_at=utc_now(), updated_at=utc_now(), items=[
                           ImageBatchItem(index=0, source_id="a"), ImageBatchItem(index=1, source_id="b")])
    store.create(first)
    store.update_item("old", 0, status="failed", outcome_unknown=True, error="已发送，回执丢失")
    with pytest.raises(ValueError, match="正在处理"):
        store.assert_draft_idle("d")
    store.update_item("old", 1, status="failed", outcome_unknown=True,
                      error="等待 Google 登录超时，本次尚未发送修图请求；登录后可重新执行。")
    snapshot = store.get("old").snapshot()
    assert snapshot["terminal"] and snapshot["failed"] == 2
    assert [item["outcome_unknown"] for item in snapshot["items"]] == [True, False]
    store.assert_draft_idle("d")
    store.create(first.model_copy(update={"conversation_id": "manual", "created_at": utc_now()}))
    assert store.latest_for_draft("d").conversation_id == "manual"
    assert store.get("old").snapshot() == snapshot


def test_batch_uses_real_pydantic_direct_without_creating_a_conversation(monkeypatch, app_dir):
    raw = ai_model_probe_service._image_edit_probe_bytes()
    source = app_dir / "source.png"
    source.write_bytes(raw)
    calls = []

    class Images:
        async def edit(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(raw).decode(), url=None)])

    class FakeProvider(Provider):
        @property
        def name(self): return "test"
        @property
        def base_url(self): return "https://example.com/v1"
        @property
        def client(self): return SimpleNamespace(images=Images())

    monkeypatch.setattr(ai_direct_request_service, "create_pydantic_model_binding",
                        lambda *a, **k: replace(_binding(required=("image_edit",)), model=OpenAIImagesModel("test-image", provider=FakeProvider())))

    def process(item):
        rows = ai_direct_request_service.edit_images(app_dir=app_dir, use_case_id="image.translate",
            model={}, required_capabilities=("image_edit",), prompt="翻译", images=[{**item, "path": str(source)}],
            size="1024x1024", quality="medium", count=1, timeout_seconds=30)
        return {"ok": True, "imagePoolItems": [{"id": item["id"], "preview_url": "/file?path=result.png"}], "native": rows}

    result = run_image_batch(**arguments(process, lambda result: None, count=4))
    assert result["image_batch"]["success"] == 4
    assert len(calls) == 4
    assert get_context().pydantic_messages.get(result["conversation_id"]) is None
    assert all(call["n"] == 1 for call in calls)


@pytest.mark.parametrize("strategy", ["append", "replace_all", "replace_selected"])
def test_facade_saves_each_result_without_losing_other_images(monkeypatch, app_dir, strategy):
    from erp_web.facades import image_facade
    from erp_web.services import image_translate_service
    from tests.test_domain_write_capabilities import _seed_product

    context = get_context()
    product = _seed_product("batch-product")
    sources = [{"id": str(index), "url": f"https://example.com/{index}.png",
                "origin": "source", "selected": True, "order": index} for index in range(5)]
    product["source"]["image_pool"] = sources
    product["drafts"]["mercadolibre"]["images"] = [
        {"asset_id": str(index), "role": "main" if index == 0 else "detail", "order": index}
        for index in range(5)
    ]
    product = context.products.save_product(product)
    draft_id = product["drafts"]["mercadolibre"]["draft_id"]
    raw = ai_model_probe_service._image_edit_probe_bytes()

    real_edit = image_translate_service.edit_images
    def fake_edit(app, product, config, *, image_ids, **kwargs):
        if image_ids == ["2"]:
            raise RuntimeError("图片服务返回 502")
        return real_edit(app, product, config, image_ids=image_ids,
                         provider=lambda cfg, req: [{"bytes": raw, "source_id": image_ids[0]}], **kwargs)

    monkeypatch.setattr(image_translate_service, "edit_images", fake_edit)
    response, status = image_facade.edit_images_payload({
        "product_id": product["product_id"], "source_image_ids": [str(i) for i in range(5)],
        "prompt": "翻译成俄语", "platform": "mercadolibre", "draft_id": draft_id,
        "apply_to_draft": True, "draft_image_strategy": strategy,
    })
    assert status == 200
    assert response["image_batch"]["success"] == 4
    assert response["image_batch"]["failed"] == 1
    saved = context.products.load_product_from_index(product["product_id"], "")
    assert len(saved["source"]["image_pool"]) == 9
    draft = context.products.draft_record(draft_id)
    assert len(draft["images"]) == {"append": 9, "replace_all": 4, "replace_selected": 5}[strategy]
    for item in response["imagePoolItems"]:
        assert (app_dir / item["path"]).exists()
        assert item["derived_from_id"] in {"0", "1", "3", "4"}
        assert any(ref["asset_id"] == item["id"] for ref in draft["images"])


def test_batch_progress_route_uses_domain_record_without_auxiliary_conversation():
    from erp_web.http_route_units import ai_work_routes
    from erp_web.facades.ai_chat_facade import ui_messages_payload
    from urllib.parse import urlparse

    def process(source):
        return {"ok": True, "imagePoolItems": [{"preview_url": "/file?path=result.png"}]}
    result = run_image_batch(**arguments(process, lambda result: None, count=1))
    conversation_id = result["conversation_id"]
    responses = []
    handler = SimpleNamespace(send_json=lambda payload, *args: responses.append(payload))
    assert ai_work_routes.handle_get(handler, urlparse(f"/api/v1/ai-work/conversations/{conversation_id}/image-batch"))
    assert responses[0]["image_batch"]["success"] == 1
    ui, status = ui_messages_payload(conversation_id)
    assert status == 404
    assert ui["error_code"] == "PYDANTIC_MESSAGE_HISTORY_NOT_FOUND"


def test_batch_progress_includes_preparation_before_batch_and_after_preflight_failure():
    from erp_web.facades.image_facade import image_batch_payload
    from erp_web.schemas.image_capabilities import DraftImagesPrepareResult

    store = get_context().image_batches
    queued = DraftImagesPrepareResult(
        draft_id="draft-progress", batch_id="prep-progress", status="queued",
        fingerprint="f", message="已提交套图", planned_count=6,
    )
    store.start_preparation(queued, "{}")
    progress = image_batch_payload(queued.batch_id)
    assert progress["image_batch"] is None
    assert progress["image_preparation"]["planned_count"] == 6
    assert progress["image_preparation"]["status"] == "queued"
    store.finish_preparation(queued.model_copy(update={"status": "failed", "message": "图片通道连接失败，图片尚未发送。"}))
    progress = image_batch_payload(queued.batch_id)
    assert progress["image_batch"] is None
    assert progress["image_preparation"]["status"] == "failed"
    assert "尚未发送" in progress["image_preparation"]["message"]
    assert image_batch_payload("missing")["image_preparation"] is None


def test_run_image_batch_on_created_fires_before_processing_and_canvas_status_route_is_lightweight(monkeypatch):
    from urllib.parse import urlparse
    from erp_web.http_route_units import get_routes
    from erp_web.services import gemini_canvas_runtime

    events = []

    def process(source):
        events.append(("process", source["id"]))
        return {"ok": True, "imagePoolItems": [{"preview_url": "/file?path=result.png"}]}

    result = run_image_batch(
        **arguments(process, lambda _: None, count=1),
        on_created=lambda batch_id: events.append(("created", batch_id)),
    )
    assert events == [("created", result["conversation_id"]), ("process", "0")]

    monkeypatch.setattr(
        gemini_canvas_runtime,
        "canvas_accounts_status",
        lambda: {"scope": "desktop", "desktop_online": True, "accounts": [{"id": "a1", "status": "signed_in"}]},
    )
    responses = []
    handler = SimpleNamespace(send_json=lambda payload, *args: responses.append(payload))
    assert get_routes.handle_get(handler, urlparse("/api/ai-config/canvas/status"))
    assert responses == [{
        "ok": True,
        "canvas_status": {"scope": "desktop", "desktop_online": True, "accounts": [{"id": "a1", "status": "signed_in"}]},
    }]


def test_image_edit_emits_transient_data_image_batch_sse_before_tool_completes(tmp_path, monkeypatch):
    import asyncio
    import json
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from erp_web.runtime_units import image_capabilities
    from erp_web.services.image_batch_service import emit_image_batch_started
    from tests.ai_code_mode_helpers import discovering_tools
    from tests.test_draft_edit_capabilities import seed_draft
    from tests.test_native_agent_integration import body, service

    app, _draft_id = seed_draft()
    product_id = app.products.load_products_index()[0]["product_id"]
    product = app.db.load_product_model(product_id)
    product["source"]["image_pool"] = [
        {"id": "img-1", "url": "https://img.example.com/1.jpg", "origin": "source", "status": "ready"}
    ]
    app.products.save_product(product)

    def fake_process(context, prod, req_body, *, translate, actor="user", on_created=None):
        batch_id = req_body.get("request_id") or "ai_image_test_live"
        if on_created is not None:
            on_created(batch_id)
        return {
            "ok": True,
            "imagePoolItems": [{"id": "gen-1", "preview_url": "/file?path=gen-1.png"}],
            "message": "已生成 1 张。",
            "image_batch": {
                "conversation_id": batch_id,
                "draft_id": "",
                "total": 1,
                "success": 1,
                "failed": 0,
                "terminal": True,
                "items": [{"index": 0, "source_id": "img-1", "status": "success", "outcome_unknown": False, "result_asset_ids": ["gen-1"]}],
            },
        }

    monkeypatch.setattr(image_capabilities, "process_selected_images", fake_process)

    @discovering_tools("image_edit")
    async def model(messages, info):
        if any(isinstance(part, ToolReturnPart) and part.tool_name == "image_edit" for msg in messages for part in msg.parts):
            yield "修图已完成。"
        else:
            yield {0: DeltaToolCall(
                name="image_edit",
                json_args=json.dumps({"product_id": product_id, "source_image_ids": ["img-1"], "prompt": "去背景"}),
                tool_call_id="edit-live-1",
            )}

    chunks: list[bytes] = []
    ui = service(tmp_path, FunctionModel(stream_function=model), build_global_chat_toolset(app))
    asyncio.run(ui.prepare_run(body("帮我把主图去掉背景")).stream(chunks.append))
    raw_sse = b"".join(chunks).decode("utf-8", errors="ignore")
    assert '"type":"data-image-batch"' in raw_sse or '"type": "data-image-batch"' in raw_sse
    assert "edit-live-1" in raw_sse
    assert "ai_image_" in raw_sse


def test_superseded_image_keeps_provider_result_without_applying_old_request():
    from pydantic_ai import CancellationToken
    from erp_web.services.ai_run_cancellation import bind_cancellation_token

    token = CancellationToken()
    saved = []

    def process(source):
        token.cancel()
        return {"ok": True, "imagePoolItems": [{"preview_url": "/file?path=old.png"}]}

    with bind_cancellation_token(token):
        result = run_image_batch(**arguments(process, saved.append, count=1))
    assert not saved
    item = result["image_batch"]["items"][0]
    assert item["status"] == "failed"
    assert item["result_urls"] == ["/file?path=old.png"]


def test_canvas_content_block_keeps_input_feedback_and_continues_other_images():
    from erp_web.services.desktop_connection_service import DesktopUnavailable

    def process(source):
        if source["id"] == "1":
            error = DesktopUnavailable("Gemini 在输入检查阶段拦截了本次修图请求（PROHIBITED_CONTENT）。")
            error.code = "CANVAS_CONTENT_BLOCKED"
            error.trace = {"channel": "gemini_canvas", "prompt_block_reason": "PROHIBITED_CONTENT", "attempts": 1}
            raise error
        return {"ok": True, "imagePoolItems": [{"id": source["id"], "preview_url": "/result.png"}]}

    batch = run_image_batch(**arguments(process, lambda _: None, count=3), prepare_workers=lambda: 1)["image_batch"]
    assert [row["status"] for row in batch["items"]] == ["success", "failed", "success"]
    failed = batch["items"][1]
    assert failed["error_code"] == "CANVAS_CONTENT_BLOCKED"
    assert "输入检查阶段" in failed["error"]
    assert failed["trace"]["prompt_block_reason"] == "PROHIBITED_CONTENT"
    assert "finish_reason" not in failed["trace"]
    assert not failed["outcome_unknown"]


def test_canvas_stops_remaining_images_and_preserves_completed_receipts():
    from erp_web.services.capability_errors import BusinessCapabilityError

    entered = []
    def process(source):
        entered.append(source["id"])
        if len(entered) == 2:
            raise BusinessCapabilityError("CANVAS_REQUEST_NOT_SENT", "已检测到 Canvas 预览，但翻译连接未就绪。")
        return {"ok": True, "imagePoolItems": [{"id": "translated", "preview_url": "/translated.png"}]}

    snapshot = run_image_batch(**arguments(process, lambda _: None), prepare_workers=lambda: 1)["image_batch"]
    assert entered == ["0", "1"] and snapshot["terminal"]
    assert snapshot["items"][0]["result_asset_ids"] == ["translated"]
    assert snapshot["items"][1]["started_at"]
    assert all(row["status"] == "failed" and not row["outcome_unknown"] for row in snapshot["items"][1:])
    assert all(not row["started_at"] and "尚未发送" in row["error"] for row in snapshot["items"][2:])


def test_multi_draft_batches_respect_dynamic_channel_worker_limit_and_short_priority(tmp_path):
    import time

    store = ImageBatchStore(tmp_path / "batches.sqlite3")
    lock = Lock()
    active = peak = 0
    first_wave_filled = Event()
    release_first_wave = Event()
    start_order: list[str] = []

    def make_process(tag: str):
        def process(source):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                start_order.append(tag)
                if tag == "d_first_9" and start_order.count("d_first_9") == 6:
                    first_wave_filled.set()
            if tag == "d_first_9" and int(source["id"]) < 6:
                assert release_first_wave.wait(5)
            else:
                time.sleep(0.015)
            with lock:
                active -= 1
            return {"ok": True, "imagePoolItems": [{"id": f"{tag}_{source['id']}", "preview_url": "/x.png"}]}
        return process

    scope = "desktop:conn-3acct"
    # 模拟 3 个 Google 账号（workers=6）下同时跑 5 份草稿（9/9/11/11/8 张）：
    # 全局护栏虽为 8，但同一桌面通道跨草稿峰值绝不能超过 6；且首份 9 张占满 6 槽后，最短的 8 张草稿应紧随其后优先启动。
    specs = [
        ("d_first_9", 9),
        ("d_second_9", 9),
        ("d_big_11a", 11),
        ("d_big_11b", 11),
        ("d_short_8", 8),
    ]
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        first_fut = pool.submit(
            run_image_batch,
            store=store, app_dir=tmp_path, product_id="p0", draft_id="d_first_9", request_id="req_first_9",
            prompt="set", sources=[{"id": str(i)} for i in range(9)],
            process=make_process("d_first_9"), persist=lambda _: None,
            max_workers=6, slot_scope=scope,
        )
        assert first_wave_filled.wait(5)
        other_futs = [
            pool.submit(
                run_image_batch,
                store=store, app_dir=tmp_path, product_id=f"p{idx}", draft_id=tag, request_id=f"req_{tag}",
                prompt="set", sources=[{"id": str(i)} for i in range(count)],
                process=make_process(tag), persist=lambda _: None,
                max_workers=6, slot_scope=scope,
            )
            for idx, (tag, count) in enumerate(specs[1:], start=1)
        ]
        # 给其余 4 份草稿充足时间注册 waiter，确认期间没有任何一份突破 6 路并发偷跑。
        time.sleep(0.12)
        with lock:
            assert peak == 6
            assert set(start_order) == {"d_first_9"}
        release_first_wave.set()
        for fut in [first_fut, *other_futs]:
            assert fut.result(timeout=15)["ok"]

    assert peak == 6
    # 首份 9 张（剩余 3 张 < 8）先收尾，随后最短的 8 张草稿排第 2 启动，领先于另一个 9 张和两份 11 张。
    first_seen = {tag: start_order.index(tag) for tag, _ in specs}
    assert first_seen["d_first_9"] == 0
    assert first_seen["d_short_8"] < first_seen["d_second_9"]
    assert first_seen["d_second_9"] < first_seen["d_big_11a"]
    assert first_seen["d_second_9"] < first_seen["d_big_11b"]

    # 单账号场景（workers=2）下 4 份草稿并发同样严守 2 路上限。
    active = peak = 0
    def process_two(source):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return {"ok": True, "imagePoolItems": [{"id": source["id"], "preview_url": "/x.png"}]}

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(
                run_image_batch,
                store=store, app_dir=tmp_path, product_id=f"s{i}", draft_id=f"ds{i}", request_id=f"req_s{i}",
                prompt="set", sources=[{"id": f"{i}_{j}"} for j in range(3)],
                process=process_two, persist=lambda _: None,
                max_workers=2, slot_scope="desktop:conn-1acct",
            )
            for i in range(4)
        ]
        for fut in futs:
            assert fut.result(timeout=15)["ok"]
    assert peak == 2


def test_different_slot_scopes_do_not_starve_each_other_when_one_is_saturated(tmp_path):
    store = ImageBatchStore(tmp_path / "batches.sqlite3")
    a_entered = Event()
    a_release = Event()
    b_both_entered = Event()
    b_release = Event()
    lock = Lock()
    b_active = 0
    b_peak = 0

    def process_a(source):
        a_entered.set()
        if source["id"] == "0":
            assert a_release.wait(5)
        return {"ok": True, "imagePoolItems": [{"id": f"a_{source['id']}", "preview_url": "/a.png"}]}

    def process_b(source):
        nonlocal b_active, b_peak
        with lock:
            b_active += 1
            b_peak = max(b_peak, b_active)
            if b_active == 2:
                b_both_entered.set()
        assert b_release.wait(5)
        with lock:
            b_active -= 1
        return {"ok": True, "imagePoolItems": [{"id": f"b_{source['id']}", "preview_url": "/b.png"}]}

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(
            run_image_batch,
            store=store, app_dir=tmp_path, product_id="pa", draft_id="da", request_id="req_a",
            prompt="a", sources=[{"id": str(i)} for i in range(3)],
            process=process_a, persist=lambda _: None,
            max_workers=1, slot_scope="desktop:conn-a",
        )
        assert a_entered.wait(5)
        fut_b = pool.submit(
            run_image_batch,
            store=store, app_dir=tmp_path, product_id="pb", draft_id="db", request_id="req_b",
            prompt="b", sources=[{"id": str(i)} for i in range(6)],
            process=process_b, persist=lambda _: None,
            max_workers=2, slot_scope="desktop:conn-b",
        )
        try:
            # Scope A 的 3 张短批次虽已饱和（remaining=2 < Scope B 的 6），绝不能阻塞独立的 Scope B 并发跑满 2 路。
            assert b_both_entered.wait(5)
        finally:
            b_release.set()
            a_release.set()
        assert fut_a.result(timeout=10)["ok"]
        assert fut_b.result(timeout=10)["ok"]
    assert b_peak == 2


def test_batch_slot_scope_separates_canvas_desktops_and_groups_api_models(monkeypatch, tmp_path):
    from erp_web.services import image_translate_service
    from erp_web.services.desktop_connection_service import bind_desktop_connection

    monkeypatch.setattr(
        image_translate_service.ai_gateway,
        "resolve_model_for_use_case",
        lambda *_: {"id": "gemini_canvas_browser", "connection_type": "browser", "browser_provider": "gemini"},
    )
    with bind_desktop_connection("conn-A"):
        scope_a = image_translate_service.batch_slot_scope(tmp_path, {})
    with bind_desktop_connection("conn-B"):
        scope_b = image_translate_service.batch_slot_scope(tmp_path, {})
    assert scope_a == "desktop:conn-A" and scope_b == "desktop:conn-B" and scope_a != scope_b

    monkeypatch.setattr(
        image_translate_service.ai_gateway,
        "resolve_model_for_use_case",
        lambda *_: {"id": "erp_newapi_image", "connection_type": "api", "model": "qwen-image-3.0"},
    )
    with bind_desktop_connection("conn-A"):
        api_from_desktop = image_translate_service.batch_slot_scope(tmp_path, {})
    api_from_web = image_translate_service.batch_slot_scope(tmp_path, {})
    assert api_from_desktop == api_from_web == f"api:{tmp_path}:erp_newapi_image"
