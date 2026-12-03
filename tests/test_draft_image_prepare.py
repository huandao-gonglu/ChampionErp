"""草稿图片策略：预设直出、主 AI 规划、缺图 SKU 补画与安全边界、手动保护及版本复用。"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest

from erp_web.context import get_context
from erp_web.facades import image_facade, product_facade
from erp_web.product_model.image_preparation import image_preparation_status
from erp_web.release_guard import release_guard
from erp_web.runtime_units.draft_image_prepare import prepare_draft_images
from erp_web.schemas.image_capabilities import DraftImagesPrepareRequest
from erp_web.schemas.image_sets import CustomImageSetPageSpec, SkuVisualSpec
from erp_web.services import image_set_service
from erp_web.services.capability_errors import BusinessCapabilityError
from tests.test_draft_image_workbench import finish, request as edit_request
from tests.test_image_sets import image_model, setup_sources


def prepare(draft, **kwargs):
    submitted = prepare_draft_images(
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], common_strategy=kwargs.pop("common_strategy", "preset_slots"), count=kwargs.pop("count", 3), **kwargs),
        context=get_context(),
    )
    return wait_result(submitted)


def wait_result(result):
    deadline = monotonic() + 10
    while result.status == "queued":
        assert monotonic() < deadline, "套图任务未结束"
        sleep(0.01)
        result = get_context().image_batches.preparation(result.batch_id)
    return result


def state(draft):
    context = get_context()
    draft = context.products.draft_record(draft["draft_id"])
    product = context.products.load_product_from_index(draft["product_id"], "")
    return image_preparation_status(product, draft)


def test_manual_replacement_is_protected_but_order_and_sku_selection_are_not(app_dir):
    product, draft, _ = setup_sources(app_dir)
    context = get_context()
    changed = deepcopy(draft)
    changed["images"].append({"asset_id": "pink", "role": "detail", "order": 1})
    context.products.save_draft_content(changed)
    changed = context.products.draft_record(draft["draft_id"])
    changed["images"].reverse()
    for i, ref in enumerate(changed["images"]):
        ref.update(order=i, role="main" if i == 0 else "detail")
    changed["sku_items"][0]["selected"] = not changed["sku_items"][0]["selected"]
    result, status = product_facade.save_draft_payload({"draft": changed})
    assert status == 200 and not result["draft"].get("images_manually_modified_at")
    changed = result["draft"]
    changed["images"] = [{"asset_id": "red", "role": "main", "order": 0}]
    result, status = product_facade.save_draft_payload({"draft": changed})
    assert status == 200 and result["draft"]["images_manually_modified_at"]
    assert state(draft)["status"] == "needs_confirmation"
    assert prepare(draft).status == "needs_confirmation"
    forged = {"draft_id": draft["draft_id"], "images_manually_modified_at": "",
              "image_preparation": {"mode": "generated", "fingerprint": state(draft)["fingerprint"]}}
    context.products.save_draft_content(forged)
    assert state(draft)["status"] == "needs_confirmation"


def test_keep_is_bound_to_current_content_and_needs_no_models(app_dir):
    _, draft, _ = setup_sources(app_dir)
    fingerprint = state(draft)["fingerprint"]
    assert prepare(draft, decision="keep", expected_fingerprint=fingerprint).status == "kept"
    assert prepare(draft).status == "kept"
    context = get_context()
    latest = context.products.draft_record(draft["draft_id"])
    latest["images"] = [{"asset_id": "pink", "role": "main", "order": 0}]
    product_facade.save_draft_payload({"draft": latest})
    with pytest.raises(BusinessCapabilityError, match="确认时不一致"):
        prepare(draft, decision="regenerate", expected_fingerprint=fingerprint)
    assert prepare(draft).status == "needs_confirmation"


def test_manual_edit_success_is_visible_as_manual_not_whole_set_completed(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    image_model(monkeypatch, raw)
    image_facade.process_draft_images_payload(edit_request(product, draft, ["common"]))
    result = finish(draft["draft_id"])
    assert result["image_batch"]["success"] == 1
    assert state(draft)["status"] == "needs_confirmation"
    assert state(draft)["manually_modified"]
    assert prepare(draft).status == "needs_confirmation"


def test_auto_preset_direct_generates_common_bound_and_clear_missing_sku_and_reuses(monkeypatch, app_dir, release_guard_dir):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    calls = image_model(monkeypatch, raw)
    with release_guard.serving(release_guard_dir):
        result = prepare(draft, prompt="柔和浅米色影棚光")
    # 3 张共用槽位 + 1 张有图 SKU（红色款）+ 1 张明确事实的缺图 SKU（粉色款）= 5 张！
    assert result.status == "generated" and result.generated_count == 5 and result.synthesized_sku_count == 1
    after = context.products.draft_record(draft["draft_id"])
    assert len(after["images"]) == 3 and after["images"] != draft["images"]
    assert after["sku_items"][0]["overrides"]["image_asset_id"] != "red"
    assert after["sku_items"][1]["overrides"]["image_asset_id"]  # 缺失的粉色款 SKU 已被合成并写入覆盖！
    assert any("柔和浅米色影棚光" in call["prompt"] for call in calls)
    saved = context.products.load_product_from_index(product["product_id"], "")
    assert {"common", "red", "pink"}.issubset({item["id"] for item in saved["source"]["image_pool"]})
    for item in product["source"]["image_pool"]:
        assert Path(item["path"]).read_bytes() == raw
    count = len(calls)
    assert state(draft)["status"] == "generated"
    assert prepare(draft).status == "generated" and len(calls) == count


def test_ambiguous_missing_sku_requires_visual_facts_then_succeeds_with_ai_specs(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir, ambiguous_missing_sku=True)
    calls = image_model(monkeypatch, raw)
    # 1. 未描述“规格 1”的外观时，绝不瞎画，返回 needs_sku_visual_facts 及候选参考图。
    blocked = prepare(draft)
    assert blocked.status == "needs_sku_visual_facts"
    assert len(blocked.missing_skus) == 1
    assert blocked.missing_skus[0].sku_ids == ["fact-1"]
    assert "common" in blocked.missing_skus[0].candidate_reference_ids
    assert calls == []

    # 2. 主 AI 读原图后通过 sku_visual_specs 传入真实外观描述与基准图，成功按预设合成并采用。
    done = prepare(draft, sku_visual_specs=[SkuVisualSpec(
        sku_ids=["fact-1"],
        reference_image_ids=["common"],
        visual_description="藏青色磨砂机身，含 1 个便携收纳袋。",
    )])
    assert done.status == "generated" and done.synthesized_sku_count == 1
    assert any("藏青色磨砂机身" in call["prompt"] for call in calls)
    after = get_context().products.draft_record(draft["draft_id"])
    assert after["sku_items"][1]["overrides"]["image_asset_id"]


def test_custom_plan_mode_by_main_agent_runs_without_sub_planner(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    calls = image_model(monkeypatch, raw)
    result = prepare(
        draft,
        mode="custom_plan",
        style="深空灰极简科技风",
        custom_pages=[
            CustomImageSetPageSpec(title="主图", role="main", prompt="纯白正面主图", source_image_ids=["common"]),
            CustomImageSetPageSpec(title="场景图", role="scene", prompt="书桌极简场景", source_image_ids=["common", "red"]),
        ],
    )
    assert result.status == "generated"
    assert any("深空灰极简科技风" in call["prompt"] for call in calls)
    after = get_context().products.draft_record(draft["draft_id"])
    assert len(after["images"]) == 2


@pytest.mark.parametrize("use_draft_images", [True, False])
def test_auto_selects_references_and_completes_set(monkeypatch, app_dir, use_draft_images):
    product, draft, raw = setup_sources(app_dir)
    products = get_context().products
    refs = []
    for i in range(20):
        asset_id = f"ref-{i}"
        path = app_dir / f"{asset_id}.png"
        path.write_bytes(raw)
        role = {17: "main", 18: "size", 19: "scene"}.get(i, "detail")
        product["source"]["image_pool"].append({
            "id": asset_id, "path": str(path), "usage": role, "selected": True, "is_main": role == "main",
        })
        refs.append({"asset_id": asset_id, "role": role, "order": i})
    product["source"]["image_pool"][0]["selected"] = False
    products.save_product(product)
    draft = products.draft_record(draft["draft_id"])
    draft["images"] = refs if use_draft_images else []
    products.save_draft_content(draft)
    calls = image_model(monkeypatch, raw)
    result = prepare(draft, common_strategy="redraw_each", count=6)
    assert result.status == "generated"
    common_calls = [call for call in calls if "作为各 SKU 的共用图片" in call["prompt"]]
    assert len(common_calls) == 6
    assert common_calls[0]["image_ids"] == ["ref-17"]
    used_ids = {id for call in common_calls for id in call["image_ids"]}
    assert {"ref-17", "ref-18", "ref-19"}.issubset(used_ids)


def test_partial_generation_keeps_originals_and_does_not_automatically_retry(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    calls = image_model(monkeypatch, raw, fail_scene=True)
    result = prepare(draft, common_strategy="preset_slots", count=4)
    assert result.status == "failed" and result.failed_count == 1
    after = get_context().products.draft_record(draft["draft_id"])
    assert after["images"] == draft["images"] and after["sku_items"] == draft["sku_items"]
    count = len(calls)
    repeated = prepare(draft, common_strategy="preset_slots", count=4)
    assert repeated.status == "failed" and repeated.batch_id == result.batch_id
    assert len(calls) == count


def test_manual_regenerate_does_not_ask_again_and_new_manual_edit_invalidates_result(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    latest = deepcopy(draft)
    latest["images"] = [{"asset_id": "pink", "role": "main", "order": 0}]
    product_facade.save_draft_payload({"draft": latest})
    assert prepare(draft).status == "needs_confirmation"
    image_model(monkeypatch, raw)
    result = prepare(draft, decision="regenerate", expected_fingerprint=state(draft)["fingerprint"])
    assert result.status == "generated" and prepare(draft).status == "generated"
    latest = get_context().products.draft_record(draft["draft_id"])
    latest["images"] = draft["images"]
    product_facade.save_draft_payload({"draft": latest})
    assert prepare(draft).status == "needs_confirmation"


def test_concurrent_manual_edit_before_batch_start_does_not_start_generation(monkeypatch, app_dir):
    from erp_web.services import image_translate_service

    _, draft, raw = setup_sources(app_dir)

    def edit_during_preflight(app_dir, config):
        latest = get_context().products.draft_record(draft["draft_id"])
        latest["images"] = [{"asset_id": "pink", "role": "main", "order": 0}]
        product_facade.save_draft_payload({"draft": latest})
        return 1

    monkeypatch.setattr(image_translate_service, "check_batch_connection", edit_during_preflight)
    calls = image_model(monkeypatch, raw)
    result = prepare(draft)
    assert result.status == "failed" and "准备期间已更新" in result.message
    assert calls == [] and get_context().image_batches.latest_for_draft(draft["draft_id"]) is None


def test_source_import_is_not_a_manual_edit_and_historical_processed_images_are_protected(app_dir):
    product, draft, _ = setup_sources(app_dir)
    for asset in product["source"]["image_pool"]:
        asset["origin"] = "manual"
    assert image_preparation_status(product, draft)["status"] == "unprocessed"
    product["source"]["image_pool"][0]["origin"] = "ai_generated"
    status = image_preparation_status(product, draft)
    assert status["status"] == "needs_confirmation" and not status["manually_modified"]


def test_three_drafts_queue_and_preserve_other_edits(app_dir, monkeypatch):
    from datetime import datetime, timezone
    from erp_web.facades.agent_capability_facade import build_job_status_readers
    from erp_web.runtime_units.image_capabilities import DRAFT_IMAGE_JOB_TYPE, ImageCapabilityScope, draft_images_wait
    from erp_web.runtime_units.publish_capabilities import request_product_publish
    from erp_web.schemas.image_capabilities import DraftImagesWaitRequest
    from erp_web.schemas.publish_capabilities import ProductPublishRequest, PublishRequestConfirmation

    _, first, raw = setup_sources(app_dir)
    context = get_context()
    drafts = [first] + [context.products.duplicate_draft_from_index(first["draft_id"])[0]["draft"] for _ in range(2)]
    entered = Event()
    release = Event()
    real_generate = image_set_service.generate_page
    image_model(monkeypatch, raw)

    def gated_generate(**kwargs):
        entered.set()
        assert release.wait(10)
        return real_generate(**kwargs)

    monkeypatch.setattr(image_set_service, "generate_page", gated_generate)
    reader = build_job_status_readers(context)[DRAFT_IMAGE_JOB_TYPE]
    jobs = []
    try:
        for draft in drafts:
            request = DraftImagesPrepareRequest(draft_id=draft["draft_id"], count=3, common_strategy="preset_slots")
            job = prepare_draft_images(request, context=context)
            jobs.append(job)
            assert job.status == "queued" and prepare_draft_images(request, context=context) == job
        assert len({job.batch_id for job in jobs}) == 3
        assert entered.wait(3)
        for job in jobs:
            receipt = draft_images_wait(DraftImagesWaitRequest(draft_id=job.draft_id, batch_id=job.batch_id),
                                        ImageCapabilityScope(context))
            assert reader.read_job_state(receipt.job_id).status == "running"
            _, error, _ = context.products.save_draft_content({"draft_id": job.draft_id, "description": "生图期间完成的文案"})
            assert error is None
            with pytest.raises(BusinessCapabilityError, match="套图仍在准备"):
                request_product_publish(
                    ProductPublishRequest(
                        draft_id=job.draft_id,
                        platform="ozon",
                        idempotency_key=f"op-{job.draft_id}",
                        confirmation=PublishRequestConfirmation(
                            conversation_id="conv-1",
                            tool_call_id="call-1",
                            validation_digest="a" * 64,
                            confirmed_at=datetime.now(timezone.utc),
                        ),
                    ),
                    context=context,
                )
    finally:
        release.set()
        results = [wait_result(job) for job in jobs]
    assert all(result.status == "generated" for result in results)
    for job in jobs:
        assert reader.read_job_state(job.batch_id).status == "success"
        assert context.products.draft_record(job.draft_id)["description"] == "生图期间完成的文案"


def test_chat_prepares_materials_before_native_wait_and_resumes_with_adopted_result(app_dir, tmp_path, monkeypatch):
    import asyncio
    import json
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset, build_job_status_readers
    from erp_web.services.agent_job_service import AgentJobService
    from tests.ai_code_mode_helpers import business_returns, discovering_tools
    from tests.test_native_agent_integration import CONVERSATION, body, service

    _, draft, raw = setup_sources(app_dir)
    release = Event()
    responses = []
    real_generate = image_set_service.generate_page
    image_model(monkeypatch, raw)

    def gated_generate(**kwargs):
        assert release.wait(10)
        return real_generate(**kwargs)

    monkeypatch.setattr(image_set_service, "generate_page", gated_generate)

    @discovering_tools("draft_images_prepare", "draft_attributes_read", "draft_images_wait")
    async def model(messages, info):
        replies = {part.tool_name: part.content for part in business_returns(messages)}
        args = {"draft_id": draft["draft_id"]}
        if "draft_images_prepare" not in replies:
            name = "draft_images_prepare"
            args["count"] = 3
        elif "draft_attributes_read" not in replies:
            assert replies["draft_images_prepare"]["status"] == "queued"
            name = "draft_attributes_read"
            args["scope"] = "common"
        elif "draft_images_wait" not in replies:
            assert replies["draft_attributes_read"]["product"]
            name = "draft_images_wait"
            args["batch_id"] = replies["draft_images_prepare"]["batch_id"]
        else:
            responses.append(replies["draft_images_wait"])
            yield "套图已采用。"
            return
        yield {0: DeltaToolCall(name=name, tool_call_id=name, json_args=json.dumps(args))}

    context = get_context()
    ui = service(tmp_path / "chat", FunctionModel(stream_function=model), build_global_chat_toolset(context))
    worker = AgentJobService(ui_service=ui, job_readers=build_job_status_readers(context))
    try:
        asyncio.run(ui.prepare_run(body("准备选中草稿", page_context={"page": "drafts", "selected_draft_ids": [draft["draft_id"]]})).stream(lambda _: None))
        pending = ui.call_store.pending(CONVERSATION)
        assert [call.tool_name for call in pending[0].calls] == ["draft_images_wait"]
        row, = ui.call_store.work()
        worker.execute_or_reconcile(row)
        row, = ui.call_store.work()
        assert row["status"] == "waiting_job"
        worker.execute_or_reconcile(row)
        assert ui.call_store.work()[0]["status"] == "waiting_job"
        release.set()
        wait_result(context.image_batches.latest_preparation(draft["draft_id"]))
        worker.execute_or_reconcile(row)
        worker.scan()
        deadline = monotonic() + 5
        while ui.run_registry.is_active(CONVERSATION) and monotonic() < deadline:
            sleep(.01)
        assert responses[0]["job"]["status"] == "generated"
        assert responses[0]["ok"] and not ui.call_store.pending(CONVERSATION)
    finally:
        release.set()
        worker.close()


def test_interrupted_preparation_keeps_receipt_without_resubmission(app_dir, monkeypatch):
    from erp_web.release_guard import release_guard
    from erp_web.stores.image_batch_store import ImageBatchStore

    _, draft, _ = setup_sources(app_dir)
    scheduled = []
    monkeypatch.setattr(release_guard, "start_thread", lambda *args: scheduled.append(args))
    request = DraftImagesPrepareRequest(draft_id=draft["draft_id"])
    context = get_context()
    queued = prepare_draft_images(request, context=context)
    reopened = ImageBatchStore(context.image_batches.path)
    interrupted = reopened.preparation(queued.batch_id)
    assert interrupted.status == "failed" and "待核对" in interrupted.message
    assert prepare_draft_images(request, context=context) == interrupted
    assert len(scheduled) == 1


def test_unavailable_canvas_stops_batch_before_generation(monkeypatch, app_dir):
    from erp_web.services import image_translate_service

    _, draft, raw = setup_sources(app_dir)
    checks = []

    def unavailable(app_dir, model):
        checks.append(model)
        raise RuntimeError("未找到 Gemini Canvas 原生模型通道")

    monkeypatch.setattr(image_translate_service.gemini_canvas_runtime, "is_canvas_model", lambda _: True)
    monkeypatch.setattr(image_translate_service.gemini_canvas_runtime, "check_canvas_connection", unavailable)
    calls = image_model(monkeypatch, raw)
    result = prepare(draft)
    assert result.status == "failed" and "Canvas" in result.message
    assert len(checks) == 1 and not calls and not get_context().image_batches.get(result.batch_id)


def test_replacing_source_under_same_id_before_start_stops_generation(monkeypatch, app_dir):
    from erp_web.services import image_translate_service

    product, draft, raw = setup_sources(app_dir)
    context = get_context()

    def replace_during_preflight(app_dir, config):
        latest = context.products.load_product_from_index(product["product_id"], "")
        asset = next(item for item in latest["source"]["image_pool"] if item["id"] == "common")
        replacement = app_dir / "replacement.png"
        replacement.write_bytes(raw)
        asset["path"] = str(replacement)
        context.products.save_product(latest)
        return 1

    monkeypatch.setattr(image_translate_service, "check_batch_connection", replace_during_preflight)
    calls = image_model(monkeypatch, raw)
    result = prepare(draft)
    assert result.status == "failed" and "准备期间已更新" in result.message and not calls


def test_saved_page_allows_versioned_edit_before_adoption(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    image_model(monkeypatch, raw)
    generate_page = image_set_service.generate_page
    release = Event()
    saved_page = Event()
    update_item = context.image_batches.update_item

    def hold_later_pages(**kwargs):
        if kwargs["page"].key != "main":
            assert release.wait(10)
        return generate_page(**kwargs)

    def record(*args, **changes):
        update_item(*args, **changes)
        if changes.get("status") == "success":
            saved_page.set()

    monkeypatch.setattr(image_set_service, "generate_page", hold_later_pages)
    monkeypatch.setattr(context.image_batches, "update_item", record)
    job = prepare_draft_images(
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], count=3, common_strategy="preset_slots"),
        context=context,
    )
    try:
        assert saved_page.wait(5)
        _, error, _ = context.products.save_draft_content({
            "draft_id": draft["draft_id"], "updated_at": draft["updated_at"], "description": "核对来源后的文案",
        })
        assert error is None
    finally:
        release.set()
        result = wait_result(job)
    assert result.status == "generated"
    assert context.products.draft_record(draft["draft_id"])["description"] == "核对来源后的文案"


def test_check_batch_connection_coalesces_concurrent_preflights_into_one_desktop_call(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from erp_web.services import image_translate_service

    image_translate_service.clear_batch_connection_cache()
    entered = Event()
    release = Event()
    calls = []

    def slow_check(app_dir, model):
        calls.append(model["id"])
        entered.set()
        assert release.wait(5)
        return {"ready_accounts": 3}

    monkeypatch.setattr(image_translate_service.ai_gateway, "resolve_model_for_use_case", lambda *_: {"id": "canvas-1", "connection_type": "browser", "browser_provider": "gemini", "browser_url": "https://gemini.google.com/share/x"})
    monkeypatch.setattr(image_translate_service.gemini_canvas_runtime, "is_canvas_model", lambda _: True)
    monkeypatch.setattr(image_translate_service.gemini_canvas_runtime, "check_canvas_connection", slow_check)

    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(image_translate_service.check_batch_connection, tmp_path, {}) for _ in range(10)]
        assert entered.wait(5)
        release.set()
        results = [f.result() for f in futs]

    assert results == [3] * 10
    assert len(calls) == 1
    # TTL 内后续调用直接复用缓存，不再发桌面端调用。
    assert image_translate_service.check_batch_connection(tmp_path, {}) == 3
    assert len(calls) == 1

    # 桌面返回 max_concurrency 时优先采用（按启用账号弹性伸缩：1 账号 2 并发、2 账号 4 并发、限流降载 1 并发、总护栏 8）。
    image_translate_service.clear_batch_connection_cache()
    monkeypatch.setattr(
        image_translate_service.gemini_canvas_runtime,
        "check_canvas_connection",
        lambda *_a, **_kw: {"ready_accounts": 1, "max_concurrency": 2},
    )
    assert image_translate_service.check_batch_connection(tmp_path, {}) == 2
    image_translate_service.clear_batch_connection_cache()
    monkeypatch.setattr(
        image_translate_service.gemini_canvas_runtime,
        "check_canvas_connection",
        lambda *_a, **_kw: {"ready_accounts": 2, "max_concurrency": 4},
    )
    assert image_translate_service.check_batch_connection(tmp_path, {}) == 4
    image_translate_service.clear_batch_connection_cache()
    monkeypatch.setattr(
        image_translate_service.gemini_canvas_runtime,
        "check_canvas_connection",
        lambda *_a, **_kw: {"ready_accounts": 1, "max_concurrency": 1},
    )
    assert image_translate_service.check_batch_connection(tmp_path, {}) == 1
    image_translate_service.clear_batch_connection_cache()
    monkeypatch.setattr(
        image_translate_service.gemini_canvas_runtime,
        "check_canvas_connection",
        lambda *_a, **_kw: {"ready_accounts": 6, "max_concurrency": 12},
    )
    assert image_translate_service.check_batch_connection(tmp_path, {}) == 8


def test_short_batch_jumps_ahead_of_large_batch_on_shared_image_slots(monkeypatch, tmp_path):
    import time
    from threading import BoundedSemaphore
    from erp_web.services import image_batch_service
    from erp_web.stores.image_batch_store import ImageBatchStore

    store = ImageBatchStore(tmp_path / "batches.sqlite3")
    monkeypatch.setattr(image_batch_service, "image_request_slots", BoundedSemaphore(1))

    first_started = Event()
    release_first = Event()
    order = []

    def run_item(batch_tag):
        def process(src):
            order.append(f"{batch_tag}:{src['id']}")
            if batch_tag == "big" and src["id"] == "b0":
                first_started.set()
                assert release_first.wait(5)
            return {"ok": True, "imagePoolItems": [{"id": f"{batch_tag}_{src['id']}", "preview_url": "/x.png"}]}
        return process

    big = image_batch_service.run_image_batch(
        store=store, app_dir=tmp_path, product_id="p1", draft_id="d_big", request_id="req_big",
        prompt="big", sources=[{"id": f"b{i}"} for i in range(6)],
        process=run_item("big"), persist=lambda _: None, background=True, max_workers=1,
    )
    assert big["ok"] and first_started.wait(5)
    small = image_batch_service.run_image_batch(
        store=store, app_dir=tmp_path, product_id="p2", draft_id="d_small", request_id="req_small",
        prompt="small", sources=[{"id": "s0"}, {"id": "s1"}],
        process=run_item("small"), persist=lambda _: None, background=True, max_workers=1,
    )
    assert small["ok"]
    time.sleep(0.1)
    release_first.set()

    deadline = time.time() + 10
    while time.time() < deadline:
        b1 = store.get("req_big")
        b2 = store.get("req_small")
        if b1 and b2 and not store.blocks_changes(b1) and not store.blocks_changes(b2):
            break
        time.sleep(0.02)

    assert order[0] == "big:b0"
    assert order[1:3] == ["small:s0", "small:s1"]


def test_large_batch_requires_confirmation_and_supports_common_only_and_confirm(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    # 构造 22 个独立原图 SKU，总页数 = 1 共用 + 22 SKU = 23 > 20。
    extra_pool = []
    extra_skus = []
    extra_draft_skus = []
    for idx in range(22):
        path = app_dir / f"sku_{idx}.png"
        path.write_bytes(raw)
        aid = f"sku_img_{idx}"
        extra_pool.append({
            "id": aid, "url": f"https://example.com/{aid}.png", "path": str(path),
            "origin": "1688", "usage": "sku", "selected": False, "is_main": False,
            "status": "ready", "content_sha256": f"{idx:064x}",
        })
        sid = f"sku_item_{idx}"
        extra_skus.append({"id": sid, "name": f"款式{idx}", "image_asset_id": aid, "active": True})
        extra_draft_skus.append({"sku_id": sid, "sku": sid, "selected": True, "overrides": {}})
    product["source"]["image_pool"].extend(extra_pool)
    product["sku_items"].extend(extra_skus)
    context.products.save_product(product)
    draft = context.products.draft_record(draft["draft_id"])
    draft["sku_items"] = extra_draft_skus
    context.products.save_draft_content(draft)
    draft = context.products.draft_record(draft["draft_id"])

    calls = image_model(monkeypatch, raw)
    # 1. 默认按预设全部 6 个固定槽位 + 22 个 SKU = 28 张 > 20，拦截并返回 needs_confirmation。
    blocked = prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"]), context=context)
    assert blocked.status == "needs_confirmation"
    assert blocked.planned_count == 28
    assert "超过单次自动提交上限" in blocked.message and not calls

    # 2. 改为仅生成共用主图 scope='common_only'，立刻放行并严格按所选预设配置的 6 个槽位生成。
    common_only = wait_result(prepare_draft_images(
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="common_only"),
        context=context,
    ))
    assert common_only.status == "generated"
    assert common_only.generated_count == 6 and len(calls) == 6

    # 3. 明确确认全量（confirm_large_batch=True + expected_fingerprint）放行全量生成（6 槽位 + 22 SKU）。
    latest_fp = image_preparation_status(context.products.load_product_from_index(product["product_id"], ""), context.products.draft_record(draft["draft_id"]))["fingerprint"]
    full = wait_result(prepare_draft_images(
        DraftImagesPrepareRequest(
            draft_id=draft["draft_id"],
            decision="regenerate",
            expected_fingerprint=latest_fp,
            confirm_large_batch=True,
        ),
        context=context,
    ))
    assert full.status == "generated" and full.generated_count == 28


def test_default_prepare_follows_configured_preset_slots_count_and_order(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    # 在预设中自定义 4 个固定槽位并设为平台默认：未传 common_strategy/count 时应严格按这 4 个槽位出主图。
    base_view = context.config.image_presets_view()
    custom_preset = {
        **base_view["presets"][0],
        "id": "four_slot_brand",
        "name": "四槽位品牌标准套图",
        "builtin": False,
        "default_common_strategy": "preset_slots",
        "slots": [
            {"key": "hero", "title": "白底主图", "role": "main", "prompt": "白底标准主图"},
            {"key": "benefit", "title": "核心卖点", "role": "selling_point", "prompt": "3大卖点卡片"},
            {"key": "craft", "title": "材质工艺", "role": "detail", "prompt": "材质特写"},
            {"key": "usage", "title": "使用场景", "role": "scene", "prompt": "真实场景"},
        ],
    }
    context.config.save_image_presets({
        "default_preset_by_platform": {draft["platform"]: "four_slot_brand"},
        "custom_presets": [custom_preset],
    })
    calls = image_model(monkeypatch, raw)
    result = wait_result(prepare_draft_images(
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="common_only"),
        context=context,
    ))
    assert result.status == "generated"
    assert result.generated_count == 4 and len(calls) == 4
    batch = context.image_batches.get(result.batch_id)
    assert [page.key for page in batch.image_set.pages] == ["hero", "benefit", "craft", "usage"]
    assert [page.title for page in batch.image_set.pages] == ["白底主图", "核心卖点", "材质工艺", "使用场景"]


def test_retry_after_partial_failure_reuses_succeeded_pages(monkeypatch, app_dir):
    _, draft, raw = setup_sources(app_dir)
    context = get_context()
    real_generate = image_set_service.generate_page
    image_model(monkeypatch, raw)
    attempts = []
    fail_once = {"done": False}

    def flaky_generate(**kwargs):
        key = kwargs["page"].key
        attempts.append(key)
        if key != "main" and not fail_once["done"]:
            fail_once["done"] = True
            raise RuntimeError("模拟单页失败")
        return real_generate(**kwargs)

    monkeypatch.setattr(image_set_service, "generate_page", flaky_generate)
    first = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"]), context=context))
    assert first.status == "failed" and first.generated_count >= 1 and first.failed_count == 1
    first_count = len(attempts)

    # 重试（decision='regenerate' + 同指纹）：仅补画上次失败的那 1 页，已成功的页面全部复用。
    attempts.clear()
    retried = wait_result(prepare_draft_images(
        DraftImagesPrepareRequest(
            draft_id=draft["draft_id"],
            decision="regenerate",
            expected_fingerprint=first.fingerprint,
        ),
        context=context,
    ))
    assert retried.status == "generated"
    assert len(attempts) == 1 and first_count >= 2


def test_draft_images_wait_supports_batches_and_includes_draft_label(monkeypatch, app_dir):
    from erp_web.facades.agent_capability_facade import build_job_status_readers
    from erp_web.runtime_units.image_capabilities import DRAFT_IMAGE_JOB_TYPE, ImageCapabilityScope, draft_images_wait
    from erp_web.schemas.image_capabilities import DraftImageBatchRef, DraftImagesWaitRequest

    product, draft1, raw = setup_sources(app_dir)
    context = get_context()
    draft1["title"] = "编织凉鞋夏款"
    context.products.save_draft_content(draft1)
    product2 = deepcopy(product)
    product2["product_id"] = "prod-wait-2"
    product2["name"] = "不锈钢保温杯"
    draft2 = deepcopy(product2["drafts"]["yandex"])
    draft2["draft_id"] = "draft-wait-2"
    draft2["product_id"] = "prod-wait-2"
    draft2["source_product_id"] = "prod-wait-2"
    draft2["title"] = "不锈钢保温杯"
    product2["drafts"] = {"yandex": draft2}
    context.products.save_product(product2)

    image_model(monkeypatch, raw)
    job1 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft1["draft_id"]), context=context))
    job2 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft2["draft_id"]), context=context))
    assert job1.status == "generated" and job2.status == "generated"

    scope = ImageCapabilityScope(context=context)
    # 1. 批量 wait 合并为一个持久等待组。
    ref = draft_images_wait(
        DraftImagesWaitRequest(batches=[
            DraftImageBatchRef(draft_id=draft1["draft_id"], batch_id=job1.batch_id),
            DraftImageBatchRef(draft_id=draft2["draft_id"], batch_id=job2.batch_id),
        ]),
        scope=scope,
    )
    assert ref.job_type == DRAFT_IMAGE_JOB_TYPE and ref.job_id.startswith("draft_image_wait_group_")
    reader = build_job_status_readers(context)[DRAFT_IMAGE_JOB_TYPE]
    group_state = reader.read_job_state(ref.job_id)
    assert group_state.status == "success" and "共 2 份套图已结束：成功 2 份，失败 0 份" in group_state.summary

    # 2. 单批次 wait 摘要自动带上草稿商品简称。
    single_state = reader.read_job_state(job1.batch_id)
    assert single_state.status == "success" and "「编织凉鞋夏款」" in single_state.summary
