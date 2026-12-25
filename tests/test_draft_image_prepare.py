"""草稿图片策略：预设直出、主 AI 规划、缺图 SKU 补画与安全边界、手动保护及版本复用。"""

from __future__ import annotations

from collections import Counter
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
    if kwargs.setdefault("scope", "all") != "sku_only":
        kwargs.setdefault("common_strategy", "preset_slots")
        kwargs.setdefault("count", 3)
    submitted = prepare_draft_images(
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], **kwargs),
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


def test_sku_only_protects_existing_images_and_rejects_scope_expansion(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    calls = image_model(monkeypatch, raw)
    with pytest.raises(ValueError, match="scope"):
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], prompt="只补 SKU 图")
    with pytest.raises(ValueError, match="共用"):
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="sku_only", count=3)
    draft["images"] = [{"asset_id": "pink", "role": "main", "order": 0}]
    draft["sku_items"][0].setdefault("overrides", {})["image_asset_id"] = "common"
    saved, status = product_facade.save_draft_payload({"draft": draft})
    assert status == 200 and state(draft)["status"] == "needs_confirmation"
    before = saved["draft"]
    with pytest.raises(BusinessCapabilityError, match="未绑定"):
        prepare(draft, scope="sku_only", sku_visual_specs=[{
            "sku_ids": [before["sku_items"][0]["sku_id"]], "reference_image_ids": ["common"],
            "visual_description": "试图重画已有绑定",
        }])
    result = prepare(draft, scope="sku_only", prompt="也改主图")
    assert result.status == "generated" and result.planned_count == len(calls) == 1
    assert result.synthesized_sku_count == 1 and "共用图" in result.message
    ctx = get_context()
    after = ctx.products.draft_record(draft["draft_id"])
    assert after["images"] == before["images"]
    assert after["sku_items"][0]["overrides"] == before["sku_items"][0]["overrides"]
    assert after["sku_items"][1]["overrides"]["image_asset_id"]
    assert state(draft)["status"] == "needs_confirmation"
    assert prepare(draft, scope="sku_only").status == "kept" and len(calls) == 1
    assert all(page.scope == "sku" for page in ctx.image_batches.get(result.batch_id).image_set.pages)


def _pair_draft(app_dir, *, mixed=False):
    product, draft, raw = setup_sources(app_dir)
    ctx = get_context()
    product["sku_items"].append({
        "id": "pair", "name": "双只原盒", "active": True,
        "bundle_components": [{"sku_id": product["sku_items"][0]["id"], "quantity": 2}],
    })
    ctx.products.save_product(product)
    draft = ctx.products.draft_record(draft["draft_id"])
    draft["sku_items"] = [row for row in draft["sku_items"] if mixed and row["sku_id"] == "fact-1"]
    draft["sku_items"].append({"sku_id": "pair", "sku": "pair", "selected": True, "overrides": {}})
    ctx.products.save_draft_content(draft)
    return ctx.products.draft_record(draft["draft_id"]), raw


def test_sku_only_same_item_pair_reuses_checked_source_without_generation(monkeypatch, app_dir):
    draft, _ = _pair_draft(app_dir)
    ctx = get_context()
    monkeypatch.setattr("erp_web.runtime_units.draft_image_prepare.require_model_platform",
                        lambda *args, **kwargs: pytest.fail("原图复用不需要生图模型"))
    first = prepare(draft, scope="sku_only")
    assert first.status == "needs_sku_visual_facts" and not first.batch_id
    assert first.missing_skus[0].candidate_reference_ids == ["red"]
    check = {"sku_id": "pair", "asset_id": "red", "reuse": True, "shown_quantity": 2}
    for bad in ({"shown_quantity": 1}, {"asset_id": "pink"}, {"sku_id": "fact-1"}):
        with pytest.raises(BusinessCapabilityError, match="组合"):
            prepare(draft, scope="sku_only", sku_source_checks=[{**check, **bad}])
    result = prepare(draft, scope="sku_only", sku_source_checks=[check])
    assert result.status == "kept" and result.reused_sku_count == 1 and result.generated_count == 0
    assert ctx.image_batches.latest_preparation(draft["draft_id"]) is None
    after = ctx.products.draft_record(draft["draft_id"])
    assert after["images"] == draft["images"]
    assert after["sku_items"][0]["overrides"]["image_asset_id"] == "red"


@pytest.mark.parametrize("reuse", [True, False])
def test_sku_only_mixed_reuse_and_generation(monkeypatch, app_dir, reuse):
    draft, raw = _pair_draft(app_dir, mixed=True)
    calls = image_model(monkeypatch, raw)
    result = prepare(draft, scope="sku_only", sku_source_checks=[{
        "sku_id": "pair", "asset_id": "red", "reuse": reuse, "shown_quantity": 2 if reuse else 1,
    }])
    assert result.status == "generated" and result.reused_sku_count == int(reuse)
    assert result.generated_count == len(calls) == (1 if reuse else 2)
    after = get_context().products.draft_record(draft["draft_id"])
    assert after["images"] == draft["images"]
    assets = {row["sku_id"]: row["overrides"]["image_asset_id"] for row in after["sku_items"]}
    assert assets["fact-1"] and assets["pair"] and (assets["pair"] == "red") == reuse


def test_sku_only_large_batch_counts_only_missing_and_keeps_scope(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    calls = image_model(monkeypatch, raw)
    monkeypatch.setattr("erp_web.runtime_units.draft_image_prepare.LARGE_IMAGE_BATCH_THRESHOLD", 0)
    first = prepare(draft, scope="sku_only")
    assert first.status == "needs_confirmation" and first.planned_count == 1
    assert "sku_only" in first.message and "common_only" not in first.message and not calls
    with pytest.raises(BusinessCapabilityError, match="确认时不一致"):
        prepare(draft, scope="all", confirm_large_batch=True, expected_fingerprint=first.fingerprint)
    assert not calls
    result = prepare(draft, scope="sku_only", confirm_large_batch=True, expected_fingerprint=first.fingerprint)
    assert result.status == "generated" and len(calls) == 1
    assert get_context().products.draft_record(draft["draft_id"])["images"] == draft["images"]


def test_sku_only_concurrent_binding_keeps_manual_image_and_does_not_partially_apply(monkeypatch, app_dir):
    draft, raw = _pair_draft(app_dir, mixed=True)
    ctx = get_context()
    image_model(monkeypatch, raw)
    from erp_web.runtime_units import draft_image_prepare
    run_batch = draft_image_prepare.run_image_batch

    def replace_before_adoption(**kwargs):
        # 活动批次会拒绝人工保存。模拟批次结束、任务采用前的短窗口。
        result = run_batch(**kwargs)
        latest = ctx.products.draft_record(draft["draft_id"])
        row = next(row for row in latest["sku_items"] if row["sku_id"] == "fact-1")
        row.setdefault("overrides", {})["image_asset_id"] = "pink"
        _, error, _ = ctx.products.save_draft_content(latest)
        assert not error
        return result

    monkeypatch.setattr(draft_image_prepare, "run_image_batch", replace_before_adoption)
    result = prepare(draft, scope="sku_only", sku_source_checks=[{
        "sku_id": "pair", "asset_id": "red", "reuse": True, "shown_quantity": 2,
    }])
    assert result.status == "failed" and "未替换" in result.message
    after = ctx.products.draft_record(draft["draft_id"])
    assert after["images"] == draft["images"]
    assets = {row["sku_id"]: row.get("overrides", {}).get("image_asset_id") for row in after["sku_items"]}
    assert assets["fact-1"] == "pink" and not assets["pair"]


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
    batch = get_context().image_batches.get(result.batch_id)
    pages = batch.image_set.pages
    common = [page for page in pages if page.scope == "common"]
    assert len(common) == 6
    assert common[0].role == "main" and common[0].source_image_ids == ["ref-17"]
    used_ids = {asset_id for page in common for asset_id in page.source_image_ids}
    assert {"ref-17", "ref-18", "ref-19"}.issubset(used_ids)
    assert Counter(tuple(call["image_ids"]) for call in calls) == Counter(tuple(page.source_image_ids) for page in pages)
    adopted = products.draft_record(draft["draft_id"])["images"]
    generated = {item.source_id: item.result_asset_ids[0] for item in batch.items}
    assert [ref["asset_id"] for ref in adopted] == [generated[page.key] for page in common]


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
            request = DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all", count=3, common_strategy="preset_slots")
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
            args["scope"] = "all"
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
    request = DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all")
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
        DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all", count=3, common_strategy="preset_slots"),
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
    blocked = prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all"), context=context)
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
            draft_id=draft["draft_id"], scope="all",
            decision="regenerate",
            expected_fingerprint=latest_fp,
            confirm_large_batch=True,
        ),
        context=context,
    ))
    assert full.status == "generated" and full.generated_count == 28


def test_large_batch_threshold_dynamically_expands_for_bundle_skus(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    # 构造 12 个普通 SKU + 10 个不同构成的组合 SKU：共用 6 + 普通 12 + 组合 10 = 28 张 <= 动态上限 (20 + 10 = 30)。
    extra_pool = []
    extra_skus = []
    extra_draft_skus = []
    for idx in range(12):
        path = app_dir / f"reg_sku_{idx}.png"
        path.write_bytes(raw)
        aid = f"reg_sku_img_{idx}"
        extra_pool.append({
            "id": aid, "url": f"https://example.com/{aid}.png", "path": str(path),
            "origin": "1688", "usage": "sku", "selected": False, "is_main": False,
            "status": "ready", "content_sha256": f"{idx + 100:064x}",
        })
        sid = f"reg_sku_{idx}"
        extra_skus.append({"id": sid, "name": f"普通款{idx}", "image_asset_id": aid, "active": True})
        extra_draft_skus.append({"sku_id": sid, "sku": sid, "selected": True, "overrides": {}})
    for b_idx in range(10):
        bid = f"bundle_sku_{b_idx}"
        extra_skus.append({
            "id": bid,
            "name": f"组合装{b_idx}",
            "image_asset_id": "",
            "active": True,
            "bundle_components": [{"sku_id": f"reg_sku_{b_idx}", "quantity": 2}],
        })
        extra_draft_skus.append({"sku_id": bid, "sku": bid, "selected": True, "overrides": {}})
    product["source"]["image_pool"].extend(extra_pool)
    product["sku_items"].extend(extra_skus)
    context.products.save_product(product)
    draft = context.products.draft_record(draft["draft_id"])
    draft["sku_items"] = extra_draft_skus
    context.products.save_draft_content(draft)
    draft = context.products.draft_record(draft["draft_id"])

    calls = image_model(monkeypatch, raw)
    result = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all"), context=context))
    assert result.status == "generated"
    assert result.generated_count == 28 and len(calls) == 28


def test_large_batch_threshold_caps_at_sixty_even_with_many_bundle_skus(monkeypatch, app_dir):
    product, draft, raw = setup_sources(app_dir)
    context = get_context()
    # 构造 10 个普通 SKU + 46 个不同构成的组合 SKU：共用 6 + 普通 10 + 组合 46 = 62 张 > 兜底上限 60。
    extra_pool = []
    extra_skus = []
    extra_draft_skus = []
    for idx in range(10):
        path = app_dir / f"cap_sku_{idx}.png"
        path.write_bytes(raw)
        aid = f"cap_sku_img_{idx}"
        extra_pool.append({
            "id": aid, "url": f"https://example.com/{aid}.png", "path": str(path),
            "origin": "1688", "usage": "sku", "selected": False, "is_main": False,
            "status": "ready", "content_sha256": f"{idx + 200:064x}",
        })
        sid = f"cap_sku_{idx}"
        extra_skus.append({"id": sid, "name": f"基础款{idx}", "image_asset_id": aid, "active": True})
        extra_draft_skus.append({"sku_id": sid, "sku": sid, "selected": True, "overrides": {}})
    for b_idx in range(46):
        bid = f"cap_bundle_{b_idx}"
        child_idx = b_idx % 10
        qty = (b_idx // 10) + 2
        extra_skus.append({
            "id": bid,
            "name": f"组合装{b_idx}",
            "image_asset_id": "",
            "active": True,
            "bundle_components": [{"sku_id": f"cap_sku_{child_idx}", "quantity": qty}],
        })
        extra_draft_skus.append({"sku_id": bid, "sku": bid, "selected": True, "overrides": {}})
    product["source"]["image_pool"].extend(extra_pool)
    product["sku_items"].extend(extra_skus)
    context.products.save_product(product)
    draft = context.products.draft_record(draft["draft_id"])
    draft["sku_items"] = extra_draft_skus
    context.products.save_draft_content(draft)
    draft = context.products.draft_record(draft["draft_id"])

    calls = image_model(monkeypatch, raw)
    blocked = prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all"), context=context)
    assert blocked.status == "needs_confirmation"
    assert blocked.planned_count == 62
    assert "兜底上限（60 张）" in blocked.message
    assert "组合 SKU 图 46 张" in blocked.message
    assert not calls

    latest_fp = image_preparation_status(
        context.products.load_product_from_index(product["product_id"], ""),
        context.products.draft_record(draft["draft_id"]),
    )["fingerprint"]
    # 保留后台线程，等 62 张图的最终回执落库，避免高频轮询与并行写入争用磁盘。
    finished = Event()
    finish_preparation = context.image_batches.finish_preparation

    def notify_finished(result):
        finish_preparation(result)
        finished.set()

    monkeypatch.setattr(context.image_batches, "finish_preparation", notify_finished)
    queued = prepare_draft_images(
        DraftImagesPrepareRequest(
            draft_id=draft["draft_id"], scope="all",
            decision="regenerate",
            expected_fingerprint=latest_fp,
            confirm_large_batch=True,
        ),
        context=context,
    )
    assert queued.status == "queued"
    assert finished.wait(timeout=45), f"套图任务未结束，已调用 {len(calls)}/62 次"
    full = context.image_batches.preparation(queued.batch_id)
    assert full.status == "generated" and full.generated_count == len(calls) == 62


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
    first = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all"), context=context))
    assert first.status == "failed" and first.generated_count >= 1 and first.failed_count == 1
    first_count = len(attempts)

    # 重试（decision='regenerate' + 同指纹）：仅补画上次失败的那 1 页，已成功的页面全部复用。
    attempts.clear()
    retried = wait_result(prepare_draft_images(
        DraftImagesPrepareRequest(
            draft_id=draft["draft_id"], scope="all",
            decision="regenerate",
            expected_fingerprint=first.fingerprint,
        ),
        context=context,
    ))
    assert retried.status == "generated"
    assert len(attempts) == 1 and first_count >= 2


def test_wait_group_is_read_only_and_recovers_new_and_saved_references(app_dir):
    import json

    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from erp_web.runtime_units.domain_job_readers import DraftImageJobStatusReader
    from erp_web.schemas.ai_tools import AiToolCommand
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.image_capabilities import DraftImagesPrepareResult
    from erp_web.services.ai_tool_runtime import AiToolRuntime
    from erp_web.stores.image_batch_store import ImageBatchStore

    context = get_context()
    store = context.image_batches
    refs = [{"draft_id": f"d{i}", "batch_id": f"{i:03d}" + "x" * 197} for i in range(50)]
    for ref in refs:
        store.start_preparation(DraftImagesPrepareResult(**ref, status="generated", fingerprint="", message="已完成"), "{}")
    old_id = "draft_image_wait_group_" + "a" * 24
    with store._connect() as conn:
        conn.execute("INSERT INTO draft_image_wait_groups VALUES (?, ?)",
                     (old_id, json.dumps([ref["batch_id"] for ref in refs[:2]])))

    runtime = AiToolRuntime(
        toolset=build_global_chat_toolset(context),
        execution_context=AiExecutionContext.create(
            timeout_seconds=10, budget_profile="test", permissions={"product.read"}, allow_write=False,
        ),
    )

    def wait(call_id, batches):
        return runtime.execute(AiToolCommand(call_id=call_id, tool_name="draft_images_wait", tool_version="1",
                                             arguments={"batches": batches}, round=1))

    with store._connect() as conn:
        before = conn.execute("PRAGMA data_version").fetchone()
        result = wait("group", refs)
        assert result.ok, result.to_dict()
        job_id = result.to_dict()["output"]["job_id"]
        assert wait("duplicate", refs[:1] * 2).to_dict()["output"]["job_id"] == refs[0]["batch_id"]
        assert not wait("mismatch", [refs[0], {**refs[0], "draft_id": "other"}]).ok
        assert conn.execute("PRAGMA data_version").fetchone() == before

    reopened = ImageBatchStore(store.path)
    reader = DraftImageJobStatusReader(reopened.preparation, load_wait_group=reopened.wait_group)
    assert "成功 50 份" in reader.read_job_state(job_id).summary
    assert "成功 2 份" in reader.read_job_state(old_id).summary
    assert reader.read_job_state(job_id[:-1]).status == "failed"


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
    job1 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft1["draft_id"], scope="all"), context=context))
    job2 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft2["draft_id"], scope="all"), context=context))
    assert job1.status == "generated" and job2.status == "generated"

    scope = ImageCapabilityScope(context=context)
    # 1. 批量 wait 合并为一个可恢复的引用。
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


def _generate_manual_image_set(monkeypatch, app_dir, *, fail_scene=False, count=3):
    product, draft, raw = setup_sources(app_dir)
    calls = image_model(monkeypatch, raw, fail_scene=fail_scene)
    plan_res, plan_status = image_facade.plan_draft_image_set_payload({
        "product_id": product["product_id"],
        "draft_id": draft["draft_id"],
        "updated_at": draft["updated_at"],
        "source_image_ids": ["common"],
        "sku_ids": [row["sku_id"] for row in draft["sku_items"] if row.get("selected")],
        "common_strategy": "preset_slots",
        "count": count,
    })
    assert plan_status == 200
    request_id = "draft_image_set_manual_1"
    gen_res, gen_status = image_facade.generate_draft_image_set_payload({
        "product_id": product["product_id"],
        "draft_id": draft["draft_id"],
        "updated_at": plan_res["updated_at"],
        "request_id": request_id,
        "plan": plan_res["plan"],
    })
    assert gen_status == 200
    done = finish(draft["draft_id"])
    return product, draft, raw, calls, request_id, done["image_batch"]


def test_manual_image_set_inspect_and_apply_to_draft(monkeypatch, app_dir):
    from erp_web.business_query_composition import build_business_data_catalog
    from erp_web.product_model.draft_progress import compute_draft_progress, draft_progress_facts_from_raw
    from erp_web.runtime_units.draft_image_prepare import apply_draft_image_set
    from erp_web.runtime_units.image_capabilities import prepare_image_desktop_handoff
    from erp_web.runtime_units.product_write_capabilities import ProductWriteCapabilityScope, draft_read
    from erp_web.schemas.business_data import DataReadRequest
    from erp_web.schemas.image_capabilities import DraftImageSetApplyRequest
    from erp_web.schemas.product_write_capabilities import DraftReadRequest

    product, draft, _raw, calls, request_id, batch = _generate_manual_image_set(monkeypatch, app_dir)
    context = get_context()
    assert batch["success"] == 5 and batch["failed"] == 0
    # 手动生成套图只写入素材池，尚未应用到草稿。
    before = context.products.draft_record(draft["draft_id"])
    assert before["images"] == draft["images"]
    assert not (before["sku_items"][0].get("overrides") or {}).get("image_asset_id")

    # 1. draft_read 立即暴露 pending_image_set 摘要。
    read_res = draft_read(
        DraftReadRequest(draft_id=draft["draft_id"]),
        ProductWriteCapabilityScope(products=context.products, image_batches=context.image_batches),
    )
    pending = read_res.draft.image_preparation.get("pending_image_set")
    assert pending and pending["batch_id"] == request_id and pending["source"] == "manual"
    assert pending["terminal"] is True and pending["success"] == 5 and pending["already_applied"] is False

    # 2. 共用业务查询 draft.image_set 返回完整套图页与状态。
    catalog = build_business_data_catalog(context)
    inspected = catalog.read(
        DataReadRequest(resource="draft.image_set", params={"draft_id": draft["draft_id"]}),
        permissions={"draft.read"},
    )
    assert inspected.data["has_image_set"] is True
    assert inspected.data["batch_id"] == request_id
    assert inspected.data["source"] == "manual"
    assert inspected.data["already_applied"] is False
    assert inspected.data["applicable_common_count"] == 3
    assert inspected.data["applicable_sku_count"] == 2
    assert len(inspected.data["pages"]) == 5

    # 3. draft_images_prepare(auto) 不会忽视手动套图而重复生图，也不会触发桌面交接。
    call_count = len(calls)
    assert prepare_image_desktop_handoff(context, "draft_images_prepare", {"draft_id": draft["draft_id"], "scope": "all"}) is None
    auto_res = prepare(draft)
    assert auto_res.status == "needs_confirmation" and auto_res.batch_id == request_id
    assert "draft_image_set_apply" in auto_res.message
    assert len(calls) == call_count

    # 4. 调用 draft_image_set_apply 应用到草稿（纯本地写入，零模型调用）。
    applied = apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft["draft_id"]), context=context)
    assert applied.changed is True and applied.source == "manual" and applied.batch_id == request_id
    assert applied.applied_common_count == 3 and applied.applied_sku_count == 2
    assert len(applied.applied_sku_ids) == 2
    assert applied.image_preparation_status == "generated"
    assert len(calls) == call_count

    after = context.products.draft_record(draft["draft_id"])
    assert len(after["images"]) == 3 and after["images"][0]["role"] == "main"
    assert after["images"] != draft["images"]
    assert after["sku_items"][0]["overrides"]["image_asset_id"]
    assert after["sku_items"][1]["overrides"]["image_asset_id"]
    assert after["image_preparation"]["mode"] == "generated"
    assert after["image_preparation"]["batch_id"] == request_id

    progress = compute_draft_progress(draft_progress_facts_from_raw(after))
    img_step = next(step for step in progress["steps"] if step["key"] == "images")
    assert img_step["state"] == "done"

    # 5. 应用后 draft_read 不再报 pending_image_set，重复应用幂等，auto 准备直接复用。
    read_after = draft_read(
        DraftReadRequest(draft_id=draft["draft_id"]),
        ProductWriteCapabilityScope(products=context.products, image_batches=context.image_batches),
    )
    assert "pending_image_set" not in read_after.draft.image_preparation
    assert read_after.draft.image_preparation["status"] == "generated"

    again = apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft["draft_id"]), context=context)
    assert again.changed is False and again.updated_at == after["updated_at"]
    assert prepare(draft).status == "generated" and len(calls) == call_count


def test_manual_image_set_apply_partial_failure_scope_and_page_keys(monkeypatch, app_dir):
    from erp_web.runtime_units.draft_image_prepare import apply_draft_image_set
    from erp_web.schemas.image_capabilities import DraftImageSetApplyRequest

    _product, draft, _raw, _calls, request_id, batch = _generate_manual_image_set(
        monkeypatch, app_dir, fail_scene=True, count=4,
    )
    context = get_context()
    assert batch["failed"] == 1 and batch["success"] >= 3

    # 默认严格模式遇到失败页会拒绝并给出失败与成功清单。
    with pytest.raises(BusinessCapabilityError) as exc_info:
        apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft["draft_id"]), context=context)
    assert exc_info.value.code == "IMAGE_SET_PARTIAL"
    assert exc_info.value.details["batch_id"] == request_id
    assert len(exc_info.value.details["failed_pages"]) == 1

    # 按 page_keys 指定自定义顺序且仅应用共用主图。
    success_common_keys = [
        page["key"]
        for page, item in zip(batch["image_set"]["pages"], batch["items"])
        if page["scope"] == "common" and item["status"] == "success"
    ]
    assert len(success_common_keys) >= 2
    reversed_two = [success_common_keys[1], success_common_keys[0]]
    partial_common = apply_draft_image_set(
        DraftImageSetApplyRequest(
            draft_id=draft["draft_id"],
            scope="common_only",
            page_keys=reversed_two,
        ),
        context=context,
    )
    assert partial_common.changed is True and partial_common.applied_common_count == 2 and partial_common.applied_sku_count == 0
    assert partial_common.applied_page_keys == reversed_two
    assert partial_common.image_preparation_status == "needs_confirmation"
    after_common = context.products.draft_record(draft["draft_id"])
    assert len(after_common["images"]) == 2 and after_common["images"][0]["role"] == "main"
    assert not (after_common["sku_items"][0].get("overrides") or {}).get("image_asset_id")

    # 显式 allow_partial=True 可应用该批次全部已成功页面（含 SKU），但仍不伪标全批 generated。
    partial_all = apply_draft_image_set(
        DraftImageSetApplyRequest(draft_id=draft["draft_id"], allow_partial=True),
        context=context,
    )
    assert partial_all.changed is True and len(partial_all.skipped_page_keys) == 1
    assert partial_all.applied_sku_count == 2
    assert partial_all.image_preparation_status == "needs_confirmation"


def test_manual_image_set_apply_guards_unselected_sku_missing_asset_and_cross_draft(monkeypatch, app_dir):
    from erp_web.runtime_units.draft_image_prepare import apply_draft_image_set, inspect_draft_image_set
    from erp_web.schemas.image_capabilities import DraftImageSetApplyRequest

    product, draft, _raw, _calls, request_id, batch = _generate_manual_image_set(monkeypatch, app_dir)
    context = get_context()

    # 1. 取消勾选一个 SKU 后，默认拒绝；allow_partial=True 时跳过未勾选 SKU 并应用其余页面。
    draft_unselected = deepcopy(context.products.draft_record(draft["draft_id"]))
    unselected_sku_id = draft_unselected["sku_items"][1]["sku_id"]
    draft_unselected["sku_items"][1]["selected"] = False
    context.products.save_draft_content(draft_unselected)

    with pytest.raises(BusinessCapabilityError) as exc_info:
        apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft["draft_id"]), context=context)
    assert exc_info.value.code == "IMAGE_SET_SKU_NOT_SELECTED"
    assert unselected_sku_id in exc_info.value.details["unselected_sku_ids"]

    partial = apply_draft_image_set(
        DraftImageSetApplyRequest(draft_id=draft["draft_id"], allow_partial=True),
        context=context,
    )
    assert partial.changed is True and unselected_sku_id in partial.skipped_sku_ids
    assert partial.applied_sku_count == 1

    # 2. 同商品复制的新草稿：默认无本草稿批次报错，但在 draft.image_set.product_batches 可见，传 batch_id 可跨草稿应用。
    draft_reselected = deepcopy(context.products.draft_record(draft["draft_id"]))
    draft_reselected["sku_items"][1]["selected"] = True
    context.products.save_draft_content(draft_reselected)
    dup_res, dup_err, _ = context.products.duplicate_draft_from_index(draft["draft_id"])
    assert dup_err is None
    draft2_id = dup_res["draft"]["draft_id"]

    with pytest.raises(BusinessCapabilityError) as not_found_exc:
        apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft2_id), context=context)
    assert not_found_exc.value.code == "IMAGE_SET_NOT_FOUND"

    inspected2 = inspect_draft_image_set(context, draft2_id)
    assert inspected2["has_image_set"] is False
    assert any(item["batch_id"] == request_id for item in inspected2["product_batches"])

    cross_applied = apply_draft_image_set(
        DraftImageSetApplyRequest(draft_id=draft2_id, batch_id=request_id),
        context=context,
    )
    assert cross_applied.batch_id == request_id and cross_applied.applied_common_count == 3 and cross_applied.applied_sku_count == 2

    # 3. 若生成素材从商品素材池中被删除，应明确报错 IMAGE_SET_ASSET_MISSING。
    removed_asset_id = batch["items"][0]["result_asset_ids"][0]
    latest_product = context.products.load_product_from_index(product["product_id"], "")
    latest_product["source"]["image_pool"] = [
        item for item in latest_product["source"]["image_pool"] if item["id"] != removed_asset_id
    ]
    context.products.save_product(latest_product)
    with pytest.raises(BusinessCapabilityError) as missing_exc:
        apply_draft_image_set(DraftImageSetApplyRequest(draft_id=draft["draft_id"]), context=context)
    assert missing_exc.value.code == "IMAGE_SET_ASSET_MISSING"


def test_draft_image_set_apply_tool_discovery_and_not_direct_only(app_dir):
    from types import SimpleNamespace
    from erp_web.ai_capability_composition import APPLICATION_CAPABILITY_CATALOG, _WRITE_CAPABILITIES
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from erp_web.services.ai_tool_discovery import match_tool_queries

    assert "draft_image_set_apply" in APPLICATION_CAPABILITY_CATALOG.tools
    assert "draft_image_set_apply" in _WRITE_CAPABILITIES
    toolset = build_global_chat_toolset(get_context())
    binding = toolset.get("draft_image_set_apply")
    assert binding is not None
    assert not binding.direct_only
    assert binding.desktop_policy is None
    assert binding.unavailable_reason is None

    defs = [
        SimpleNamespace(name=name, description=item.definition.description)
        for name, item in toolset.bindings.items()
    ]
    ctx = SimpleNamespace(discovered_tool_names=())
    for query in ("应用套图", "手动生成套图", "采用套图"):
        hits = match_tool_queries(ctx, [query], defs)
        assert "draft_image_set_apply" in hits, f"查询 {query!r} 未命中 draft_image_set_apply：{hits}"


def test_draft_image_set_apply_respects_authorized_draft_scope(monkeypatch, app_dir):
    from datetime import datetime, timedelta, timezone
    from erp_web.facades.agent_capability_facade import build_global_chat_toolset
    from erp_web.schemas.ai_tools import AiToolExecutionError
    from erp_web.schemas.ai_trace import AiExecutionContext

    _product, draft, _raw, _calls, request_id, _batch = _generate_manual_image_set(monkeypatch, app_dir)
    context = get_context()
    toolset = build_global_chat_toolset(context)
    binding = toolset.get("draft_image_set_apply")
    assert binding is not None

    deadline = datetime.now(timezone.utc) + timedelta(minutes=5)
    denied_ctx = AiExecutionContext(
        task_run_id="run-1",
        attempt_id="attempt-1",
        deadline_at=deadline,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        permissions=frozenset({"image.write", "draft.read", "product.read"}),
        business_scope={"target_draft_ids": '["other-draft"]'},
        idempotency_context={"operation_key": "op-denied"},
        allow_write=True,
    )
    with pytest.raises(AiToolExecutionError) as denied_exc:
        binding.executor({"draft_id": draft["draft_id"]}, denied_ctx)
    assert denied_exc.value.code == "DRAFT_OUTSIDE_AUTHORIZED_SCOPE"

    allowed_ctx = AiExecutionContext(
        task_run_id="run-2",
        attempt_id="attempt-2",
        deadline_at=deadline,
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        permissions=frozenset({"image.write", "draft.read", "product.read"}),
        business_scope={"target_draft_ids": f'["{draft["draft_id"]}"]'},
        idempotency_context={"operation_key": "op-allowed"},
        allow_write=True,
    )
    result = binding.executor({"draft_id": draft["draft_id"]}, allowed_ctx)
    assert result["changed"] is True and result["batch_id"] == request_id and result["source"] == "manual"


def test_background_prepare_detaches_parent_request_operation_deadline(monkeypatch, app_dir):
    import time
    from erp_web.services.external_request_context import request_context, request_operation

    _product, draft, raw = setup_sources(app_dir)
    context = get_context()
    image_model(monkeypatch, raw)
    orig_generate_page = image_set_service.generate_page
    seen_contexts: list[tuple[float | None, int | None]] = []

    def wrapped_generate_page(**kwargs):
        time.sleep(0.08)
        ctx = request_context("desktop://local", timeout=180, source="desktop")
        seen_contexts.append((ctx.deadline_at, ctx.max_operation_requests))
        return orig_generate_page(**kwargs)

    monkeypatch.setattr(image_set_service, "generate_page", wrapped_generate_page)

    with request_operation(
        "ai_tool:draft_images_prepare",
        deadline_at=time.time() + 0.02,
        max_operation_requests=1,
    ):
        queued = prepare_draft_images(
            DraftImagesPrepareRequest(draft_id=draft["draft_id"], scope="all", count=2),
            context=context,
        )
    assert queued.status == "queued"
    finished = wait_result(queued)
    assert finished.status == "generated"
    assert seen_contexts
    assert all(deadline is None and limit is None for deadline, limit in seen_contexts)


def test_draft_images_wait_group_summary_reports_succeeded_drafts_and_partial_image_counts(monkeypatch, app_dir):
    from erp_web.facades.agent_capability_facade import build_job_status_readers
    from erp_web.runtime_units.image_capabilities import DRAFT_IMAGE_JOB_TYPE, ImageCapabilityScope, draft_images_wait
    from erp_web.schemas.image_capabilities import DraftImageBatchRef, DraftImagesWaitRequest

    product, draft1, raw = setup_sources(app_dir)
    context = get_context()
    draft1["title"] = "智能语音夜灯"
    context.products.save_draft_content(draft1)
    product2 = deepcopy(product)
    product2["product_id"] = "prod-wait-partial-2"
    product2["name"] = "搅拌杯配件"
    draft2 = deepcopy(product2["drafts"]["yandex"])
    draft2["draft_id"] = "draft-wait-partial-2"
    draft2["product_id"] = "prod-wait-partial-2"
    draft2["source_product_id"] = "prod-wait-partial-2"
    draft2["title"] = "搅拌杯配件"
    product2["drafts"] = {"yandex": draft2}
    context.products.save_product(product2)

    image_model(monkeypatch, raw, fail_scene=False)
    job1 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft1["draft_id"], scope="all", count=2), context=context))
    assert job1.status == "generated"

    image_model(monkeypatch, raw, fail_scene=True)
    job2 = wait_result(prepare_draft_images(DraftImagesPrepareRequest(draft_id=draft2["draft_id"], scope="all", common_strategy="preset_slots", count=4), context=context))
    assert job2.status == "failed"

    ref = draft_images_wait(
        DraftImagesWaitRequest(batches=[
            DraftImageBatchRef(draft_id=draft1["draft_id"], batch_id=job1.batch_id),
            DraftImageBatchRef(draft_id=draft2["draft_id"], batch_id=job2.batch_id),
        ]),
        scope=ImageCapabilityScope(context=context),
    )
    reader = build_job_status_readers(context)[DRAFT_IMAGE_JOB_TYPE]
    group_state = reader.read_job_state(ref.job_id)
    assert group_state.status == "failed"
    assert "图片成功" in group_state.summary
    assert f"已成功：「智能语音夜灯」({draft1['draft_id']})" in group_state.summary
    assert f"「搅拌杯配件」({draft2['draft_id']})" in group_state.summary
    assert "成功" in group_state.error and "可部分采用或重提复用" in group_state.error

    single_state = reader.read_job_state(job2.batch_id)
    assert single_state.status == "failed"
    assert "draft_image_set_apply(allow_partial=true)" in single_state.summary


def test_product_image_read_surfaces_timeout_and_fatal_model_errors(monkeypatch, app_dir):
    from datetime import datetime, timedelta, timezone
    from erp_web.runtime_units.image_capabilities import ImageCapabilityScope, product_image_read
    from erp_web.schemas.ai_trace import AiExecutionContext
    from erp_web.schemas.image_capabilities import ProductImageReadRequest
    from erp_web.services import ai_direct_request_service, ai_model_config
    from erp_web.services.ai_model_errors import AIHTTPError, AIModelRequestError
    from erp_web.services.capability_errors import BusinessCapabilityError

    product, draft, _raw = setup_sources(app_dir)
    context = get_context()
    monkeypatch.setattr(
        ai_model_config,
        "resolve_ai_model",
        lambda *_a, **_k: {
            "id": "vision-1",
            "name": "VisionModel",
            "model": "vision-1",
            "capabilities": [ai_model_config.CAP_IMAGE_UNDERSTANDING],
        },
    )
    execution = AiExecutionContext(
        task_run_id="run-read-1",
        attempt_id="attempt-1",
        deadline_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        budget_profile="global.chat.default",
        actor_id="local-user",
        tenant_id="local",
        permissions=frozenset({"product.read"}),
        business_scope={"conversation_id": "conv-read-1"},
        allow_write=False,
    )
    scope = ImageCapabilityScope(context=context)
    req = ProductImageReadRequest(product_id=product["product_id"], asset_id="common", question="读取尺寸")

    monkeypatch.setattr(
        ai_direct_request_service,
        "image_to_text",
        lambda **_k: (_ for _ in ()).throw(AIModelRequestError("Request timed out.")),
    )
    with pytest.raises(BusinessCapabilityError) as timeout_err:
        product_image_read(req, scope=scope, execution=execution)
    assert timeout_err.value.code == "IMAGE_READ_TIMEOUT"
    assert timeout_err.value.retryable is True
    assert "超时" in str(timeout_err.value)

    monkeypatch.setattr(
        ai_direct_request_service,
        "image_to_text",
        lambda **_k: (_ for _ in ()).throw(
            AIHTTPError(
                status_code=402,
                reason="Payment Required",
                detail="quota exhausted",
                model_id="vision-1",
                model_name="vision-1",
                api_style="openai",
                endpoint="api.example/openai",
                use_case_id="global.chat",
                model_display_name="VisionModel",
            )
        ),
    )
    with pytest.raises(BusinessCapabilityError) as fatal_err:
        product_image_read(req, scope=scope, execution=execution)
    assert fatal_err.value.code == "AI_PROVIDER_PAYMENT_REQUIRED"
    assert fatal_err.value.retryable is False
    assert (fatal_err.value.details or {}).get("model_id") == "vision-1"
