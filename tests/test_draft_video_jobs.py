"""桌面制作中同时修改草稿、账号恢复和等待组的业务回归。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Event

import pytest

from erp_shared.video_contracts import DraftVideoItem
from erp_web.context import get_context
from erp_web.facades.agent_capability_facade import build_job_status_readers
from erp_web.schemas.video_capabilities import DRAFT_VIDEO_JOB_TYPE, DraftVideosWaitRequest
from erp_web.services.draft_video_jobs import prepare_videos, scan_video_jobs
from erp_web.services.video_jobs import _wait, control_task
from erp_web.services.video_preparation_view import preparation_view
from erp_web.stores.video_job_store import VideoJobStore
from tests.test_video_production import batch, seed_video, track
from tests.video_desktop_client import connected_video_client


def _save(ctx, draft, **changes):
    payload = {key: draft[key] for key in ("draft_id", "updated_at", "target_sites")}
    _, error, _ = ctx.products.save_draft_content({**payload, **changes})
    assert error is None
    return ctx.products.draft_record(draft["draft_id"])


def _submit(ctx, key="test", **overrides):
    item = DraftVideoItem.model_validate({"draft_id": "ice-draft", "audio_mode": "mute", **overrides})
    return prepare_videos(ctx, [item], operation_key=key)[0]


def _status(ctx, *results):
    reader = build_job_status_readers(ctx)[DRAFT_VIDEO_JOB_TYPE]
    group = DraftVideosWaitRequest(items=[dict(draft_id=r["draft_id"], task_id=r["task_id"]) for r in results])
    return reader.read_job_state(group.group_id())


@pytest.mark.parametrize("platform", ["ozon", "mercadolibre"])
@pytest.mark.parametrize("source", [True, False], ids=["source", "slideshow"])
def test_other_platforms_make_video_in_pool_without_draft_adoption(app_dir, tmp_path, platform, source):
    ctx = get_context()
    product, draft = seed_video(ctx, videos=int(source), images=2, platform=platform)
    view = preparation_view(ctx, product, draft)
    assert view["action"] == ("source" if source else "slideshow"), view["reason"]
    assert view["can_adopt"] is False and view["recommended_adopt"] is False
    options = ({"preset": "music_only", "audio_mode": "replace_bgm", "bgm_id": "builtin:fresh_showcase"}
               if source else {"image_ids": ["ice-1", "ice-0"]})
    assert _submit(ctx, "adopt", adopt=True, **options)["status"] == "skipped"
    task = _submit(ctx, "pool", adopt=view["recommended_adopt"], **options)
    store = VideoJobStore(ctx.paths.data_dir)
    with connected_video_client(ctx, tmp_path / "desktop") as calls:
        job = _wait(store, task["task_id"], 20)
        assert job["status"] == "completed", job
        assert job["adoption"] == "pool_only"
        assert calls == ["video.render"]
    pool = ctx.products.find_indexed_product("ice")["source"]["video_pool"]
    originals = {entry["id"] for entry in product["source"].get("video_pool", [])}
    assert job["video_id"] not in originals
    assert {entry["id"] for entry in pool} == originals | {job["video_id"]}
    current = ctx.products.draft_record("ice-draft")
    assert not current["video_asset_ids"]
    assert current["sku_items"] == draft["sku_items"]


def test_batch_deduplicates_render_each_draft_authorized_current_sku_selection(app_dir, tmp_path):
    ctx = get_context()
    product, draft = seed_video(ctx, images=2, videos=2)
    store = VideoJobStore(ctx.paths.data_dir)
    sibling = ctx.products.duplicate_draft_from_index("ice-draft")[0]["draft"]
    unaffected = ctx.products.duplicate_draft_from_index("ice-draft")[0]["draft"]
    keys = [row["id"] for row in product["source"]["video_pool"]]
    rows = draft["sku_items"]
    rows[1]["overrides"]["video_asset_ids"] = []
    rows[2]["overrides"]["video_asset_ids"] = keys[::-1]
    _save(ctx, draft, sku_items=rows)

    items = [DraftVideoItem(draft_id=key, preset="slideshow", image_ids=["ice-1", "ice-0"], audio_mode="mute")
             for key in ("ice-draft", "missing", sibling["draft_id"])]
    a, bad, b = prepare_videos(ctx, items, operation_key="batch")
    assert [a["status"], bad["status"], b["status"]] == ["waiting_desktop", "failed", "waiting_result"]
    assert _status(ctx, a, b).status == "running"
    assert _status(ctx, {**a, "draft_id": sibling["draft_id"]}).status == "failed"
    assert prepare_videos(ctx, items, operation_key="batch") == [a, bad, b]
    assert len(store.list_jobs()) == 2

    def during_render(_report):
        latest = ctx.products.draft_record("ice-draft")
        latest["sku_items"][0]["pricing_overrides"] = {"common": {"packaging_cost_cny": 8}}
        _save(ctx, latest, title="渲染中修改标题", sku_items=latest["sku_items"])
        _save(ctx, sibling, video_asset_ids=[keys[1]])

    with connected_video_client(ctx, tmp_path / "device", before_report=during_render) as calls:
        first = _wait(store, a["task_id"], 20)
        scan_video_jobs(ctx)
        second = store.get(b["task_id"])
        assert first["status"] == "completed", first
        assert first["adopted_sku_ids"] == ["red"]
        assert second["video_id"] == first["video_id"] and second["adoption"] == "conflict"
        assert second["status"] == "review" and second["reused"]
        assert calls == ["video.render"]
    evidence = _status(ctx, a, b).model_dump(mode="json")
    assert evidence["status"] == "partial" and [row["adoption"] for row in evidence["items"]] == ["adopted", "conflict"]
    assert "options" not in evidence["items"][0]
    result = ctx.products.draft_record("ice-draft")
    assert result["video_asset_ids"] == [first["video_id"]] and result["title"] == "渲染中修改标题"
    assert result["sku_items"][0]["pricing_overrides"]["common"]["packaging_cost_cny"] == 8
    assert [r["overrides"].get("video_asset_ids") for r in result["sku_items"]] == [None, [], keys[::-1]]
    assert ctx.products.draft_record(sibling["draft_id"])["video_asset_ids"] == [keys[1]]
    assert not ctx.products.draft_record(unaffected["draft_id"])["video_asset_ids"]
    assert len(ctx.products.find_indexed_product("ice")["source"]["video_pool"]) == 3


@pytest.mark.parametrize("change", ["sku_empty", "deselect", "clear", "missing_image"])
def test_render_conflict_keeps_movie_and_latest_choices(app_dir, tmp_path, change):
    ctx = get_context()
    product, draft = seed_video(ctx, images=1)
    store = VideoJobStore(ctx.paths.data_dir)
    original = product["source"]["video_pool"][0]["id"]
    if change == "clear":
        draft = _save(ctx, draft, video_asset_ids=[original])
        assert _submit(ctx, "existing")["status"] == "skipped"
    task = _submit(ctx, image_ids=["ice-0"], remake=True)

    def edit(_report):
        if change == "missing_image":
            from pathlib import Path
            Path(product["source"]["image_pool"][0]["path"]).write_bytes(b"changed")
        elif change == "clear":
            _save(ctx, draft, video_asset_ids=[])
        else:
            if change == "sku_empty":
                draft["sku_items"][0]["overrides"]["video_asset_ids"] = []
            else:
                draft["sku_items"][0]["selected"] = False
            _save(ctx, draft, sku_items=draft["sku_items"])

    with connected_video_client(ctx, tmp_path / "device", before_report=edit):
        job = _wait(store, task["task_id"], 15)
    assert job["status"] == "review" and job["adoption"] == "conflict" and job["project_id"]
    assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
    assert [asset["id"] for asset in ctx.products.find_indexed_product("ice")["source"]["video_pool"]] == [
        original, job["video_id"]]


def test_mixed_batch_only_advances_own_images_respects_pause_and_cancel(app_dir, tmp_path):
    ctx = get_context()
    seed_video(ctx)
    seed_video(ctx, "desk", videos=0, images=3)
    seed_video(ctx, "lamp", videos=0, images=2)
    desk, lamp = batch(ctx, "desk"), batch(ctx, "lamp")
    result = prepare_videos(ctx, [
        DraftVideoItem(draft_id="ice-draft", audio_mode="mute"),
        DraftVideoItem(draft_id="desk-draft", image_batch_id=desk, audio_mode="mute"),
        DraftVideoItem(draft_id="lamp-draft", image_batch_id=lamp, audio_mode="mute"),
        DraftVideoItem(draft_id="desk-draft", image_batch_id=lamp, audio_mode="mute"),
    ], operation_key="mixed")
    assert [r["status"] for r in result] == ["waiting_desktop", "waiting_images", "waiting_images", "failed"]
    store = VideoJobStore(ctx.paths.data_dir)
    desk_task, lamp_task = result[1]["task_id"], result[2]["task_id"]
    store.control(desk_task, "pause")
    with connected_video_client(ctx, tmp_path / "device",
                                ocr=lambda *_: {"files": [], "ocr": track(count=0)}) as calls:
        source = _wait(store, result[0]["task_id"], 8)
        assert source["status"] == "no_subtitles" and calls == ["video.ocr"]
        assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
        for index in range(2):
            ctx.image_batches.update_item(desk, index, status="success")
            ctx.image_batches.update_item(lamp, index, status="success" if not index else "failed")
        scan_video_jobs(ctx)
        assert store.get(desk_task)["status"] == "paused"
        partial = store.get(lamp_task)
        assert partial["status"] == "awaiting_selection" and "缺少共用页 2" in partial["reason"]
        invalid = _submit(ctx, "wrong", draft_id="lamp-draft", task_id=lamp_task, image_ids=["lamp-1"])
        assert invalid["status"] == "failed" and store.get(lamp_task)["status"] == "awaiting_selection"
        control_task(ctx, {"product_id": "lamp", "task_id": lamp_task, "action": "cancel"})
        store.control(desk_task, "resume")
        scan_video_jobs(ctx)
        finished = _wait(store, desk_task, 15)
        assert finished["status"] == "completed", finished
        assert [r["id"] for r in finished["images"]] == ["desk-0", "desk-1"]
        assert store.get(lamp_task)["status"] == "cancelled" and not store.directory(lamp_task).exists()
        assert calls == ["video.ocr", "video.render"]
    assert _status(ctx, *result[:3]).status == "partial"


def test_one_request_concurrent_replay_restart_and_choice(app_dir, tmp_path):
    ctx = get_context()
    seed_video(ctx, videos=2)
    store = VideoJobStore(ctx.paths.data_dir)
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(copy_context().run, _submit, ctx, "original", preset="original", audio_mode="keep")
                   for _ in range(4)]
        ids = [f.result()["task_id"] for f in futures]
    assert len(set(ids)) == 1 and len(store.list_jobs()) == 1
    with connected_video_client(ctx, tmp_path / "device") as calls:
        task = _wait(store, ids[0], 12)
        assert task["status"] == "awaiting_selection" and calls == ["video.preview"]
        bad = _submit(ctx, "bad", task_id=ids[0], audio_mode="keep", source_ref="f"*64)
        assert bad["status"] == "failed" and store.get(ids[0])["status"] == "awaiting_selection"
        params = {"task_id": ids[0], "audio_mode": "keep", "source_ref": task["candidates"][1]["ref"]}
        selected = _submit(ctx, "choice", **params)
        assert selected["adoption"] == "adopted" and selected["video_id"] == params["source_ref"]
        assert _submit(ctx, "choice", **params) == selected
    before = ctx.products.draft_record("ice-draft")
    with store.edit(ids[0]) as row:
        row.update(status="finalizing", adoption_pending=True)
    scan_video_jobs(ctx, startup=True)
    assert store.get(ids[0])["status"] == "completed"
    assert ctx.products.draft_record("ice-draft")["updated_at"] == before["updated_at"]


def test_cancel_translation_does_not_hold_product_lock_or_commit(app_dir, tmp_path, monkeypatch):
    from erp_web.facades import desktop_facade
    ctx = get_context()
    _, draft = seed_video(ctx)
    started, release, done = Event(), Event(), Event()

    def translate(_body):
        started.set()
        assert release.wait(8)
        done.set()
        return {"ok": True, "translations": {"0": "Ледоходы", "1": "Для снега"}}, 200

    monkeypatch.setattr(desktop_facade, "text_translate_payload", translate)
    job = _submit(ctx, preset="translate")
    store = VideoJobStore(ctx.paths.data_dir)
    with connected_video_client(ctx, tmp_path / "device", ocr=lambda *_: {"files": [], "ocr": track()}) as calls:
        assert started.wait(6)
        try:
            assert store.get(job["task_id"])["status"] == "translating"
            _save(ctx, draft, title="翻译中仍可编辑")
            control_task(ctx, {"product_id": "ice", "task_id": job["task_id"], "action": "cancel"})
        finally:
            release.set()
            assert done.wait(2)
        assert calls == ["video.ocr"]
    assert store.get(job["task_id"])["status"] == "cancelled"
    assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]


def test_pause_while_rendering_waits_before_adoption(app_dir, tmp_path):
    ctx = get_context()
    seed_video(ctx, videos=0, images=1)
    store = VideoJobStore(ctx.paths.data_dir)
    task = _submit(ctx, image_ids=["ice-0"])
    target = {"product_id": "ice", "task_id": task["task_id"]}

    def pause(_report):
        control_task(ctx, {**target, "action": "pause"})

    with connected_video_client(ctx, tmp_path / "device", before_report=pause):
        job = _wait(store, task["task_id"], 12)
        assert job["status"] == "paused" and job["video_id"]
        assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
        scan_video_jobs(ctx, startup=True)
        assert store.get(task["task_id"])["status"] == "paused"
        result = control_task(ctx, {**target, "action": "resume"})
        assert result["adoption"] == "adopted"
    assert ctx.products.draft_record("ice-draft")["video_asset_ids"] == [job["video_id"]]


def test_explicit_partial_image_set_adopts_video_without_applying_images(app_dir, tmp_path):
    ctx = get_context()
    _, draft = seed_video(ctx, videos=0, images=3)
    _save(ctx, draft, images=[])
    batch_id = batch(ctx, "ice")
    ctx.image_batches.update_item(batch_id, 0, status="success")
    ctx.image_batches.update_item(batch_id, 1, status="failed")
    first = _submit(ctx, image_batch_id=batch_id)
    assert first["status"] == "awaiting_selection"
    task = first["task_id"]
    assert _submit(ctx, "other", task_id=task, image_ids=["ice-2"])["status"] == "failed"
    result = _submit(ctx, "choice", task_id=task, image_ids=["ice-0"])
    assert result["task_id"] == task and result["status"] == "waiting_desktop"
    with connected_video_client(ctx, tmp_path / "device") as calls:
        job = _wait(VideoJobStore(ctx.paths.data_dir), task, 12)
    assert calls == ["video.render"]
    assert job["adoption"] == "adopted" and job["image_batch_id"] == batch_id
    saved = ctx.products.draft_record("ice-draft")
    assert saved["images"] == [] and saved["video_asset_ids"] == [job["video_id"]]


def test_shared_clean_reuses_verified_project_across_drafts(app_dir, tmp_path):
    ctx = get_context()
    seed_video(ctx)
    other = ctx.products.duplicate_draft_from_index("ice-draft")[0]["draft"]
    store = VideoJobStore(ctx.paths.data_dir)
    items = [DraftVideoItem(draft_id=key, audio_mode="mute", erase_mode="solid")
             for key in ("ice-draft", other["draft_id"])]
    first, second = prepare_videos(ctx, items, operation_key="shared-clean")

    def verify(report):
        if "quality" in report["result"]:
            report["result"]["quality"]["residual"] = {"checks": [0.375, 1.125], "issues": []}

    assert second["status"] == "waiting_result"
    with connected_video_client(ctx, tmp_path / "device", before_report=verify,
                                ocr=lambda *_: {"ocr": track(), "files": []}) as calls:
        ready = _wait(store, first["task_id"], 15)
        scan_video_jobs(ctx)
        reused = store.get(second["task_id"])
    assert calls == ["video.ocr", "video.render"]
    for row in (ready, reused):
        assert row["status"] == "completed", row.get("reason")
        assert row["adoption"] == "adopted" and row["verify_original"]
        assert row["project_id"] == ready["project_id"] and row["video_id"] == ready["video_id"]
        assert ctx.products.draft_record(row["draft_id"])["video_asset_ids"] == [ready["video_id"]]
    assert reused["reused"] and reused["steps"] == []


def test_image_generation_and_video_share_real_preparation_batch(app_dir, tmp_path, monkeypatch):
    """仅替代图片供应商。通过实际套图准备入口、扫描器和桌面合成校验整条依赖。"""
    from io import BytesIO
    from itertools import count

    from PIL import Image
    from erp_web.runtime_units.draft_image_prepare import prepare_draft_images
    from erp_web.schemas.image_capabilities import DraftImagesPrepareRequest
    from erp_web.services import image_translate_service
    from tests.test_draft_image_prepare import wait_result
    from tests.test_image_sets import setup_sources

    ctx = get_context()
    setup_sources(app_dir)
    product, _ = seed_video(ctx, videos=0, images=2)
    for row in product["source"]["image_pool"]:
        row.update(origin="source", target_language="original")
    ctx.products.save_product(product)
    release = Event()
    serial = count()
    edit = image_translate_service.edit_images

    def generate(*_):
        assert release.wait(8)
        index = next(serial)
        output = BytesIO()
        Image.new("RGB", (800, 800), (20 + 70 * index, 95, 160)).save(output, format="PNG")
        return [{"bytes": output.getvalue()}]

    def provider(*args, **kwargs):
        return edit(*args, provider=generate, **kwargs)

    monkeypatch.setattr(image_translate_service, "edit_images", provider)
    result = prepare_draft_images(DraftImagesPrepareRequest(
        draft_id="ice-draft", common_strategy="preset_slots", scope="common_only", count=3,
    ), context=ctx)
    store = VideoJobStore(ctx.paths.data_dir)
    try:
        assert result.status == "queued"
        task = _submit(ctx, image_batch_id=result.batch_id)
        assert task["status"] == "waiting_images", task
        scan_video_jobs(ctx)
        assert store.get(task["task_id"])["status"] == "waiting_images"
    finally:
        release.set()
    assert wait_result(result).status == "generated"
    applied = [row["asset_id"] for row in ctx.products.draft_record("ice-draft")["images"]]
    assert len(applied) == 3 and not {"ice-0", "ice-1"}.intersection(applied)
    with connected_video_client(ctx, tmp_path / "client") as calls:
        scan_video_jobs(ctx)
        finished = _wait(store, task["task_id"], 18)
        assert finished["status"] == "completed", finished.get("reason")
        assert calls == ["video.render"]
    assert finished["options"]["image_ids"] == applied
    assert finished["adoption"] == "adopted"


def test_full_image_set_can_be_applied_after_registration(app_dir, tmp_path):
    ctx = get_context()
    _, draft = seed_video(ctx, videos=0, images=3)
    draft = _save(ctx, draft, images=[])
    batch_id = batch(ctx, "ice", status="success")
    task = _submit(ctx, image_batch_id=batch_id)
    assert task["status"] == "awaiting_selection"
    store = VideoJobStore(ctx.paths.data_dir)
    draft = _save(ctx, draft, images=[{"asset_id": "ice-0"}, {"asset_id": "ice-2"}])
    scan_video_jobs(ctx)
    assert store.get(task["task_id"])["status"] == "awaiting_selection"
    _save(ctx, draft, images=[{"asset_id": "ice-0"}, {"asset_id": "ice-1"}])
    with connected_video_client(ctx, tmp_path / "client") as calls:
        scan_video_jobs(ctx)
        job = _wait(store, task["task_id"], 15)
    assert job["adoption"] == "adopted" and calls == ["video.render"]
    assert job["options"]["image_ids"] == ["ice-0", "ice-1"] and not job.get("candidates")



@pytest.mark.parametrize("outcome,expected", [
    ("error", "failed"), ("empty", "no_subtitles"), ("overflow", "review"),
    ("render_error", "failed"), ("restart", "failed"),
])
def test_desktop_failure_never_falls_back_or_replays(app_dir, monkeypatch, outcome, expected):
    """识别错误、空轨、超限及渲染失败分别对账。只保留已核实的轨道，不借用现成图片。"""
    from erp_web.facades import desktop_facade
    from erp_web.schemas.business_data import VideoProjectParameters
    from erp_web.services import video_jobs
    from erp_web.services.desktop_connection_service import bind_desktop_connection
    from erp_web.services.video_projects import project_view

    ctx = get_context()
    product, _ = seed_video(ctx, images=2)
    source_id = product["source"]["video_pool"][0]["id"]
    task_id = _submit(ctx)["task_id"]
    store = VideoJobStore(ctx.paths.data_dir)
    key = ctx.desktop_connections.connect(api_device_token="a" * 64)["connection_id"]

    def start(lane):
        params = desktop_facade.video_claim({"lane": lane})["task"]["params"]
        target = {"task_id": task_id, "ticket": params["ticket"]}
        assert params["task_id"] == task_id and desktop_facade.video_progress({**target, "start": True})["active"]
        return target

    with bind_desktop_connection(key):
        target = start("ocr")
        raw = track(count=0 if outcome == "empty" else 2)
        if outcome == "overflow":
            raw.update(count=61, status="overflow", trusted=[], issues=[{"time": 1.3, "reason": "字幕超过 60 段"}])
        body = ({"ok": False, "error": "字幕识别失败"} if outcome == "error"
                else {"ok": True, "result": {"files": [], "ocr": raw}})
        desktop_facade.video_report({**target, **body})
        if outcome in {"render_error", "restart"}:
            target = start("render")
            body = {"ok": False, "error": "本机渲染未完成"}
            with monkeypatch.context() as patch:
                if outcome == "restart":
                    patch.setattr(video_jobs, "finish_step", lambda ctx, store, job, **kwargs: job)
                desktop_facade.video_report({**target, **body})
        scan_video_jobs(ctx, startup=True)
        result = store.get(task_id)
        assert result["status"] == expected and not result.get("video_id")
        assert not desktop_facade.video_report({**target, **body})["accepted"]
        assert all(desktop_facade.video_claim({"lane": lane})["task"] is None for lane in ("ocr", "render"))
        assert not store.directory(task_id).exists()
    if outcome in {"overflow", "render_error", "restart"}:
        view = project_view(ctx, VideoProjectParameters(product_id="ice", project_id=result["project_id"]))
        project = view["project"]
        assert project["source_id"] == source_id and project["ocr"]["count"] == raw["count"]
        assert not project["output_id"] and not project["quality"]["passed"]
        if outcome == "overflow":
            assert result["recognized_count"] == 61 and result["review_points"][0]["time"] == 1.3
        else:
            assert len(project["options"]["masks"]) == 2 and "渲染" in project["quality"]["reason"]
    else:
        assert not result.get("project_id")
    assert not ctx.products.draft_record("ice-draft")["video_asset_ids"]
    assert [r["id"] for r in ctx.products.find_indexed_product("ice")["source"]["video_pool"]] == [source_id]



def test_pool_snapshot_is_independent_of_visible_tasks_and_draft_changes(app_dir):
    from erp_web.schemas.business_data import VideoTaskParameters
    from erp_web.services.video_projects import task_view

    ctx = get_context()
    product, draft = seed_video(ctx)
    request = VideoTaskParameters(product_id="ice", offset=20)
    initial = task_view(ctx, request)
    assert not initial["items"] and "pool_update" not in initial
    request.pool_revision = initial["pool_revision"]
    _save(ctx, draft, title="修改标题不刷新视频池")
    assert "pool_update" not in task_view(ctx, request)
    ctx.products.update_video_pool("ice", remove_id=product["source"]["video_pool"][0]["id"])
    latest = task_view(ctx, request)
    assert latest["pool_update"]["video_pool"] == [] and latest["pool_update"]["updated_at"]
    request.pool_revision = latest["pool_revision"]
    assert "pool_update" not in task_view(ctx, request)
