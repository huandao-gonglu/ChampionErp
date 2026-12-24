"""生产工具装配与原生 Deferred。可控模型验证真实工具顺序、字节预算与最终业务事实。"""
from __future__ import annotations

import asyncio
from io import BytesIO
import json
import shutil
from time import monotonic, sleep

import pytest
from PIL import Image
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessagesTypeAdapter, RetryPromptPart, ToolCallPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from erp_shared.video_contracts import DraftVideoItem
from erp_web.ai_capability_composition import APPLICATION_CAPABILITY_CATALOG, _WRITE_CAPABILITIES
from erp_web.context import get_context
from erp_web.facades.agent_capability_facade import build_global_chat_toolset, build_job_status_readers
from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
from erp_web.runtime_units.video_capabilities import VideoCapabilityScope, draft_videos_wait
from erp_web.schemas.image_capabilities import ProductImageReadRequest
from erp_web.schemas.video_capabilities import DraftVideosWaitRequest
from erp_web.services.agent_job_service import AgentJobService
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.draft_video_jobs import prepare_videos
from erp_web.services.video_jobs import _wait
from erp_web.stores.video_job_store import VideoJobStore
from tests.ai_code_mode_helpers import business_returns, discover_tools
from tests.test_domain_write_capabilities import _execution
from tests.test_native_agent_integration import CONVERSATION, body, service
from tests.test_video_production import seed_video, track
from tests.video_desktop_client import connected_video_client


def measure(messages, info):
    schemas = [(t.name, t.description, t.parameters_json_schema) for t in info.function_tools]
    # 每次模型请求只计本轮的有效 instructions。历史每条 ModelRequest 保存的副本不重复计入。
    parts = ModelMessagesTypeAdapter.dump_json(messages, include={"__all__": {"parts"}})
    return {"messages": len(parts),
            "instructions": len((info.instructions or "").encode()),
            "tools": len(json.dumps(schemas, ensure_ascii=False).encode())}


def test_native_batch_submit_independent_read_and_single_deferred_wait(app_dir, tmp_path, record_property):
    ctx = get_context()
    seed_video(ctx, images=2)
    seed_video(ctx, "lamp", videos=0, images=2)
    store = VideoJobStore(ctx.paths.data_dir)
    names = ["draft_read", "business_data_read", "draft_videos_prepare", "draft_attributes_read", "draft_videos_wait"]
    calls, sizes, replies, tasks = [], [], [], []

    async def model(messages, info):
        sizes.append(measure(messages, info))
        assert not any(isinstance(p, RetryPromptPart) for m in messages for p in m.parts)
        if discovery := discover_tools(info, *names):
            assert len(sizes) < 4
            yield {0: discovery}
            return
        returned = {p.tool_name: p.content for p in business_returns(messages)}
        if not calls:
            name, args = "draft_read", {"draft_id": "ice-draft"}
        elif len(calls) == 1:
            draft = returned["draft_read"]["draft"]
            assert draft["image_preparation"] and draft["video_preparation"]["source_count"] == 1
            assert draft["video_preparation"]["action"] == "source"
            assert draft["video_preparation"]["recommended_preset"] == "auto"
            name, args = "business_data_read", {"resource": "video.bgm_library", "fields": ["name", "id", "source"]}
        elif len(calls) == 2:
            songs = [r["id"] for r in returned["business_data_read"]["data"] if r["source"] == "builtin"]
            assert len(songs) >= 2
            name, args = "draft_videos_prepare", {"items": [
                {"draft_id": "ice-draft", "bgm_id": songs[0]},
                {"draft_id": "lamp-draft", "bgm_id": songs[1], "seconds_per_image": 1.5}]}
        elif len(calls) == 3:
            tasks.extend(returned["draft_videos_prepare"]["items"])
            assert [r["status"] for r in tasks] == ["waiting_desktop", "waiting_desktop"]
            name, args = "draft_attributes_read", {"draft_id": "ice-draft", "scope": "common"}
        elif len(calls) == 4:
            assert returned["draft_attributes_read"]["product"]
            name, args = "draft_videos_wait", {"items": [{k: row[k] for k in ("task_id", "draft_id")} for row in tasks]}
        else:
            replies.append(returned["draft_videos_wait"])
            yield "图集视频已采用，冰爪原片未识别到中文字幕，保留原片。"
            return
        calls.append(name)
        yield {0: DeltaToolCall(name=name, tool_call_id=name, json_args=json.dumps(args))}

    ui = service(tmp_path / "chat", FunctionModel(stream_function=model), build_global_chat_toolset(ctx))
    worker = AgentJobService(ui_service=ui, job_readers=build_job_status_readers(ctx))
    try:
        request = body("给这批草稿只做视频", target_draft_ids=["ice-draft", "lamp-draft"])
        asyncio.run(ui.prepare_run(request).stream(lambda _: None))
        assert calls == names, calls
        assert [r.tool_name for r in ui.call_store.pending(CONVERSATION)[0].calls] == ["draft_videos_wait"]
        row, = ui.call_store.work()
        worker.execute_or_reconcile(row)
        row, = ui.call_store.work()
        assert row["status"] == "waiting_job"
        worker.execute_or_reconcile(row)
        assert ui.call_store.work()[0]["status"] == "waiting_job" and len(store.list_jobs()) == 2
        with connected_video_client(ctx, tmp_path / "device",
                                    ocr=lambda *_: {"files": [], "ocr": track(count=0)}) as media:
            for task in tasks:
                _wait(store, task["task_id"], 20)
            assert media == ["video.render", "video.ocr"]
        worker.execute_or_reconcile(row)
        worker.scan()
        deadline = monotonic() + 7
        while ui.run_registry.is_active(CONVERSATION) and monotonic() < deadline:
            sleep(0.01)
        assert len(replies) == 1 and not ui.call_store.pending(CONVERSATION)
        evidence = replies[0]["evidence"]["items"]
        assert [r["status"] for r in evidence] == ["no_subtitles", "completed"]
        assert "ocr" not in evidence[0] and "options" not in evidence[1]
        assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
        assert ctx.products.draft_record("lamp-draft")["video_asset_ids"] == [evidence[1]["video_id"]]
        assert max(sum(entry.values()) for entry in sizes) < 140_000, sizes
        history = ui.chat_service.trusted_history(CONVERSATION)
        actual = [p.tool_name for m in history for p in m.parts if isinstance(p, ToolCallPart)]
        assert [name for name in actual if name != "search_tools"] == names
        assert actual.count("search_tools") <= 1
        record_property("video_model_context", json.dumps({"calls": actual, "sizes": sizes}))
    finally:
        worker.close()


def test_video_wait_rejects_stale_or_cross_draft_references(app_dir):
    ctx = get_context()
    seed_video(ctx)
    a, = prepare_videos(ctx, [DraftVideoItem(draft_id="ice-draft", audio_mode="mute")], operation_key="submit")
    ref = {"task_id": a["task_id"], "draft_id": "elsewhere"}
    with pytest.raises(BusinessCapabilityError, match="未找到属于"):
        draft_videos_wait(DraftVideosWaitRequest(items=[ref]), VideoCapabilityScope(ctx, lambda *_: None))
    with pytest.raises(ValidationError, match="重复"):
        DraftVideosWaitRequest(items=[ref, ref])
    tools = APPLICATION_CAPABILITY_CATALOG.tools
    assert "draft_videos_prepare" in _WRITE_CAPABILITIES and "draft_videos_wait" not in _WRITE_CAPABILITIES
    assert tools["draft_videos_prepare"].definition.required_permission == "draft.write"
    assert tools["draft_videos_wait"].definition.execution_mode == "persistent_job"
    assert tools["draft_videos_wait"].definition.required_permission == "draft.read"


def test_read_only_authorized_desktop_contact_sheets_not_movie(app_dir, tmp_path, monkeypatch):
    ctx = get_context()
    seed_video(ctx, videos=2)
    store = VideoJobStore(ctx.paths.data_dir)
    job, = prepare_videos(ctx, [DraftVideoItem(draft_id="ice-draft", audio_mode="mute")], operation_key="preview")
    with connected_video_client(ctx, tmp_path / "desktop"):
        task = _wait(store, job["task_id"], 10)
    candidates = [c["ref"] for c in task["candidates"]]
    original = {"product_id": "ice", "draft_id": "ice-draft", "task_id": task["task_id"],
                "mode": "video_preview", "asset_ids": candidates}
    config = {"ai_models": [{"id": "test", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    scope = ImageCapabilityScope(context=ctx, chat_config=config)
    sent = []

    def recognize(**values):
        sent.extend([values["image"], *values["images"]])
        return "第一组为红色，第二组为蓝色。"

    monkeypatch.setattr("erp_web.services.ai_direct_request_service.image_to_text", recognize)
    result = product_image_read(ProductImageReadRequest(**original), scope, _execution())
    assert result.scanned_asset_ids == candidates and result.images == [] and result.content.startswith("第一组")
    assert len(sent) == 2
    for image in sent:
        assert image.media_type == "image/jpeg" and Image.open(BytesIO(image.data)).size == (720, 448)
    for changes in ({"draft_id": "other"}, {"asset_ids": ["unknown"]}, {"task_id": "a"*32}):
        with pytest.raises(BusinessCapabilityError):
            product_image_read(ProductImageReadRequest(**{**original, **changes}), scope, _execution())
    path = store.directory(task["task_id"]) / task["preview_ticket"] / task["candidates"][0]["preview"]
    path.write_bytes(b"changed")
    with pytest.raises(BusinessCapabilityError, match="缩略图"):
        product_image_read(ProductImageReadRequest(**original), scope, _execution())
    assert len(sent) == 2


def test_tool_runtime_enforces_selected_scope_and_permissions(app_dir):
    from erp_web.schemas.ai_tools import AiToolCommand
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.services.ai_tool_runtime import AiToolRuntime

    ctx = get_context()
    seed_video(ctx)
    seed_video(ctx, "other")
    store = VideoJobStore(ctx.paths.data_dir)
    toolset = build_global_chat_toolset(ctx)

    def invoke(permissions, item, call_id):
        runtime = AiToolRuntime(toolset=toolset, execution_context=AiExecutionContext.create(
            timeout_seconds=10, budget_profile="test", permissions=set(permissions), allow_write=True,
            business_scope={"target_draft_ids": '["ice-draft"]'}, idempotency_context={"operation_key": call_id}))
        return runtime.execute(AiToolCommand(call_id=call_id, tool_name="draft_videos_prepare", tool_version="1",
                                              arguments={"items": [item]}, round=1))

    args = {"draft_id": "ice-draft", "preset": "original"}
    assert not invoke(["draft.read"], args, "read-only").ok
    disallowed = invoke(["draft.write"], {**args, "draft_id": "other-draft"}, "foreign")
    assert not disallowed.ok and "DRAFT_OUTSIDE_AUTHORIZED_SCOPE" in str(disallowed.to_dict())
    assert not invoke(["draft.write"], {**args, "source_ref": "http://example.com"}, "url").ok
    assert not store.list_jobs()
    result = invoke(["draft.write"], args, "selected")
    assert result.ok, result.to_dict()
    assert result.to_dict()["output"]["items"][0]["adoption"] == "adopted"
    assert ctx.products.draft_record("ice-draft")["video_asset_ids"] and not ctx.products.draft_record("other-draft")["video_asset_ids"]


def test_business_read_and_summary_share_sources_images_and_projects(app_dir, tmp_path):
    from erp_web.business_query_composition import build_business_data_catalog
    from erp_web.schemas.business_data import DataReadRequest
    from erp_web.services.video_preparation_view import preparation_view

    ctx = get_context()
    product, draft = seed_video(ctx, images=2)
    query = build_business_data_catalog(ctx)
    summary = preparation_view(ctx, product, draft)
    assert summary["image_count"] == 2 and summary["can_adopt"]

    def read(path):
        return query.read(DataReadRequest(resource="draft.video_preparation", params={"draft_id": "ice-draft"},
                                           path=path), permissions={"draft.read"})

    assert read("sources").data == summary["sources"]
    assert [item["id"] for item in read("images").data] == ["ice-0", "ice-1"]
    task = prepare_videos(ctx, [DraftVideoItem(draft_id="ice-draft", image_ids=["ice-1", "ice-0"],
                                                 audio_mode="mute", seconds_per_image=1.5)], operation_key="album")[0]
    with connected_video_client(ctx, tmp_path / "desktop"):
        job = _wait(VideoJobStore(ctx.paths.data_dir), task["task_id"], 15)
    assert job["status"] == "completed"
    assert read("reusable").data[0]["video_id"] == job["video_id"]
    assert read("sources").data == summary["sources"]
    assert read("selected").data == [job["video_id"]]
    assert read("tasks").data[0]["adoption"] == "adopted"

@pytest.mark.parametrize("prompt,full,images,video,questions", [
    ("只做套图", False, True, None, []),
    ("只做视频", False, None, True, []),
    ("选中草稿的套图和视频都做", False, True, True, []),
    ("准备草稿，套图和视频都不要动", True, False, False, []),
    ("只改价格", False, None, None, []),
    ("准备整套草稿", True, None, None, ["images", "video"]),
    ("准备草稿，视频也做一下", True, None, True, ["images"]),
    ("准备草稿，做套图，视频不要动", True, True, False, []),
])
def test_material_intent_native_calls(app_dir, tmp_path, monkeypatch, record_property,
                                     prompt, full, images, video, questions):
    """输入明确解析后的意图，核对原生提问、工具发现、真实登记与等待。价格缺资料不触发素材。"""
    from tests.test_draft_video_contracts import preparation_questions
    from tests.test_draft_image_prepare import wait_result
    from tests.test_image_sets import image_model, setup_sources

    ctx = get_context()
    _, _, raw = setup_sources(app_dir)
    outputs = image_model(monkeypatch, raw)
    product, draft = seed_video(ctx, images=2)
    for row in product["source"]["image_pool"]:
        row.update(origin="source", target_language="original")
    ctx.products.save_product(product)
    draft_id = draft["draft_id"]
    store = VideoJobStore(ctx.paths.data_dir)
    expected = ["draft_read"]
    if images:
        expected.append("draft_images_prepare")
    if video:
        expected.extend(["business_data_read", "draft_videos_prepare"])
    if questions:
        expected.append("request_user_input")
    else:
        if full:
            expected.append("draft_attributes_read")
        elif not video and not images:
            expected.append("draft_pricing_preview")
        if images:
            expected.append("draft_images_wait")
        if video:
            expected.append("draft_videos_wait")
    sizes, results = [], []

    def call(name, **params):
        return DeltaToolCall(name=name, tool_call_id=name, json_args=json.dumps(params))

    async def model(messages, info):
        sizes.append(measure(messages, info))
        assert len(sizes) < 13
        assert not any(isinstance(p, RetryPromptPart) for m in messages for p in m.parts)
        if discovery := discover_tools(info, *expected):
            yield {0: discovery}
            return
        returned = {p.tool_name: p.content for p in business_returns(messages)}
        if not returned:
            yield {0: call("draft_read", draft_id=draft_id)}
            return
        fields = returned["draft_read"]["draft"]
        summary = fields["video_preparation"]
        assert summary["source_count"] == 1 and summary["image_count"] == 2 and summary["action"] == "source"
        pending = preparation_questions(full=full, images=images, video=video,
                                        can_images=fields["image_preparation"]["status"] == "unprocessed",
                                        can_video=summary["can_adopt"])
        assert pending == questions
        if images and "draft_images_prepare" not in returned:
            yield {0: call("draft_images_prepare", draft_id=draft_id, scope="common_only", count=3)}
        elif video and "business_data_read" not in returned:
            yield {0: call("business_data_read", resource="video.bgm_library", fields=["id", "source"])}
        elif video and "draft_videos_prepare" not in returned:
            music = next(r["id"] for r in returned["business_data_read"]["data"] if r["source"] == "builtin")
            yield {0: call("draft_videos_prepare", items=[dict(draft_id=draft_id, bgm_id=music)])}
        elif pending:
            choices = ["套图和视频", "仅套图", "仅视频", "都不做"] if len(pending) == 2 else ["制作套图", "不做套图"]
            yield {0: call("request_user_input", title="草稿素材", question="1 份可处理源片，图集、待套图和已选片各 0 份。是否同时制作套图？",
                           options=choices)}
        elif full and "draft_attributes_read" not in returned:
            yield {0: call("draft_attributes_read", draft_id=draft_id, scope="common")}
        elif not (full or images or video) and "draft_pricing_preview" not in returned:
            yield {0: call("draft_pricing_preview", draft_id=draft_id)}
        else:
            waits = []
            if images and "draft_images_wait" not in returned:
                assert returned["draft_images_prepare"]["status"] == "queued", returned["draft_images_prepare"]
                waits.append(call("draft_images_wait", draft_id=draft_id, batch_id=returned["draft_images_prepare"]["batch_id"]))
            if video and "draft_videos_wait" not in returned:
                task, = returned["draft_videos_prepare"]["items"]
                waits.append(call("draft_videos_wait", items=[dict(draft_id=draft_id, task_id=task["task_id"])]))
            if waits:
                yield dict(enumerate(waits))
            else:
                results.append(returned)
                yield "已核对本次任务回执。"

    ui = service(tmp_path / "chat", FunctionModel(stream_function=model), build_global_chat_toolset(ctx))
    worker = AgentJobService(ui_service=ui, job_readers=build_job_status_readers(ctx))
    try:
        request = body(prompt, target_draft_ids=[draft_id], page_context={"page": "drafts", "selected_draft_ids": [draft_id]})
        asyncio.run(ui.prepare_run(request).stream(lambda _: None))
        if questions:
            question, = ui.dump_ui_messages(CONVERSATION)["pending_tool_calls"]
            assert question["kind"] == "input" and len(question["options"]) == (4 if len(questions) == 2 else 2)
            assert not ui.call_store.work()
        elif images or video:
            pending, *_ = ui.call_store.pending(CONVERSATION)
            assert [p.tool_name for p in pending.calls] == [s for s in expected if s.endswith("_wait")]
            if images:
                assert wait_result(ctx.image_batches.latest_preparation(draft_id)).status == "generated"
            if video:
                task, = store.list_jobs()
                with connected_video_client(ctx, tmp_path / "desktop", ocr=lambda *_: {"files": [], "ocr": track(count=0)}):
                    assert _wait(store, task["task_id"], 10)["status"] == "no_subtitles"
            for row in ui.call_store.work():
                worker.execute_or_reconcile(row)
            for row in ui.call_store.work():
                worker.execute_or_reconcile(row)
            worker.scan()
            until = monotonic() + 8
            while ui.run_registry.is_active(CONVERSATION) and monotonic() < until:
                sleep(.01)
            assert len(results) == 1
            if images:
                assert results[0]["draft_images_wait"]["job"]["status"] == "generated"
            if video:
                assert results[0]["draft_videos_wait"]["evidence"]["items"][0]["status"] == "no_subtitles"
        elif not full:
            assert "error" in results[0]["draft_pricing_preview"]
        assert bool(outputs) == bool(images)
        assert len(store.list_jobs()) == int(bool(video))
        history = ui.chat_service.trusted_history(CONVERSATION)
        calls = [p.tool_name for m in history for p in m.parts if isinstance(p, ToolCallPart)]
        assert [name for name in calls if name != "search_tools"] == expected
        assert calls.count("search_tools") <= 1
        assert max(sum(s.values()) for s in sizes) < 140_000
        record_property("material_context", json.dumps({"prompt": prompt, "calls": calls, "sizes": sizes}, ensure_ascii=False))
    finally:
        worker.close()


def test_native_video_chooses_and_crops_existing_images_without_user_prompt(app_dir, tmp_path, monkeypatch):
    """主对话先读待选图，凭原编号提交两张含局部取景的图片，不生成图片或请求人工选择。"""
    ctx = get_context()
    product, draft = seed_video(ctx, videos=0, images=4)
    pool = product["source"]["image_pool"]
    pool[0].update(origin="source", target_language="original")
    # 部分采集记录只有素材 ID，两个不同文件可能是同一画面。
    shutil.copyfile(pool[0]["path"], pool[3]["path"])
    pool[3].update(origin="source", target_language="original", content_sha256="")
    ctx.products.save_product(product)
    config = {"ai_models": [{"id": "test", "capabilities": ["chat", "tool_calling", "image_understanding"]}],
              "ai_use_case_bindings": {"global.chat": {"model_id": "test"}}}
    crop = dict(image_id="ice-2", x=0, y=.25, w=1, h=.75)
    seen, calls, submitted = [], [], []

    def read(**values):
        seen.append(values["prompt"])
        assert "保留框" in values["prompt"] and "一张也可" in values["prompt"]
        assert "场景开场" in values["prompt"] and "不代表随附" in values["prompt"]
        assert all(value in values["prompt"] for value in ("防滑冰爪", "ru", "red", "blue", "green"))
        assert all(f"ice-{i}" in values["prompt"] for i in range(3))
        assert "ice-3" not in values["prompt"]
        assert values["image"].media_type == "image/jpeg"
        return "ice-0 展示全貌，ice-2 取下面四分之三展示细节，ice-1 含冲突规格。"

    monkeypatch.setattr("erp_web.services.ai_direct_request_service.image_to_text", read)
    tools = ["draft_read", "draft_videos_prepare", "product_image_read", "draft_videos_wait"]

    async def model(messages, info):
        if discovery := discover_tools(info, *tools):
            yield {0: discovery}
            return
        returned = {p.tool_name: p.content for p in business_returns(messages)}
        assert len(calls) < 5, returned
        if not calls:
            name, args = "draft_read", {"draft_id": "ice-draft"}
        elif len(calls) == 1:
            view = returned["draft_read"]["draft"]["video_preparation"]
            assert view["action"] == "slideshow" and view["recommended_preset"] == "auto"
            name, args = "draft_videos_prepare", {"items": [dict(draft_id="ice-draft", audio_mode="mute")]}
        else:
            row, = returned["draft_videos_prepare"]["items"]
            target = {k: row[k] for k in ("task_id", "draft_id")}
            if len(calls) == 2:
                assert row["status"] == "awaiting_selection"
                assert len(row["candidates"]) == 4
                name, args = "product_image_read", dict(**target, product_id="ice", mode="locate")
            elif len(calls) == 3:
                assert "ice-2 取下面四分之三" in returned["product_image_read"]["content"]
                assert set(returned["product_image_read"]["scanned_asset_ids"]) == {"ice-0", "ice-1", "ice-2"}
                name, args = "draft_videos_prepare", {"items": [dict(**target, image_ids=["ice-0", "ice-2"], image_crops=[crop])]}
            else:
                assert row["status"] == "waiting_desktop"
                submitted.append(row)
                name, args = "draft_videos_wait", {"items": [target]}
        calls.append(name)
        yield {0: DeltaToolCall(name=name, tool_call_id=f"call_{len(calls)}", json_args=json.dumps(args))}

    ui = service(tmp_path / "chat", FunctionModel(stream_function=model), build_global_chat_toolset(ctx, chat_config=config))
    request = body("给这个草稿用现有图片做个静音视频", target_draft_ids=["ice-draft"])
    asyncio.run(ui.prepare_run(request).stream(lambda _: None))
    assert calls == ["draft_read", "draft_videos_prepare", "product_image_read", "draft_videos_prepare", "draft_videos_wait"]
    assert len(seen) == len(submitted) == 1
    assert [p.tool_name for p in ui.call_store.pending(CONVERSATION)[0].calls] == ["draft_videos_wait"]
    store = VideoJobStore(ctx.paths.data_dir)
    with connected_video_client(ctx, tmp_path / "device") as media:
        job = _wait(store, submitted[0]["task_id"], 15)
    assert media == ["video.render"] and len(store.list_jobs()) == 1
    assert job["status"] == "completed" and job["adoption"] == "adopted"
    project = store.project("ice", key=job["project_id"])[1]
    assert project["options"]["image_ids"] == ["ice-0", "ice-2"]
    assert project["options"]["image_crops"] == project["quality"]["image_crops"] == [crop]
    assert ctx.products.draft_record("ice-draft")["images"] == draft["images"]
    with pytest.raises(BusinessCapabilityError, match="待选图集任务"):
        product_image_read(ProductImageReadRequest(product_id="ice", draft_id="ice-draft",
            task_id=job["task_id"], mode="locate"), ImageCapabilityScope(context=ctx, chat_config=config), _execution())
    assert len(seen) == 1
