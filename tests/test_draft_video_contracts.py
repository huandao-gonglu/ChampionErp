"""草稿制作的意图、素材决策、采用和可恢复工程契约。"""
import pytest
from pydantic import ValidationError

from erp_shared.video_contracts import DraftVideoItem, VideoProject, VideoReceipt, WaitVideo
from erp_web.product_model.video_preparation import (
    available_images, choose_material, selection_snapshot, source_candidates,
)


def preparation_questions(*, full: bool, images: bool | None, video: bool | None,
                          can_images: bool, can_video: bool) -> list[str]:
    """可控模型只对尚未明确的可制作项提问。生产环境由主对话结合用户原话决定。"""
    if not full:
        return []
    return [name for name, choice, possible in (("images", images, can_images), ("video", video, can_video))
            if possible and choice is None]


@pytest.fixture
def materials():
    source = "https://example.com/ice.mp4"
    pool = [
        {"id": "a"*64, "source_url": source, "filename": "冰爪.mp4"},
        {"id": "b"*64, "source_url": source, "kind": "derived", "filename": "冰爪（去字幕）.mp4"},
    ]
    product = {"product_id": "ice", "source": {
        "source_videos": [{"url": source, "position": "main"}, {"url": "https://example.com/detail.mp4"}],
        "video_pool": pool,
        "image_pool": [
            {"id": "shoe", "usage": "scene"}, {"id": "ice", "usage": "main"},
            {"id": "detail", "content_sha256": "3"*64}, {"id": "copy", "content_sha256": "3"*64},
            {"id": "other", "platforms": ["ozon"]}, {"id": "bad", "status": "failed"},
            {"id": "size", "sku_id": "red"},
        ],
    }}
    draft = {"platform": "yandex", "site": "global", "draft_id": "one", "product_id": "ice",
             "images": [{"asset_id": "ice"}, {"asset_id": "shoe"}], "video_asset_ids": [],
             "sku_items": [{"sku_id": key, "selected": True, "overrides": overrides} for key, overrides in (
                 ("green", {}), ("red", {"video_asset_ids": []}), ("blue", {"video_asset_ids": ["b"*64]}))]}
    return product, draft


@pytest.mark.parametrize("full,images,video,expected", [
    (True, None, None, ["images", "video"]), (True, True, None, ["video"]),
    (True, None, False, ["images"]), (False, None, None, []),
    (False, True, None, []), (False, None, True, []), (True, True, False, []), (True, False, False, []),
])
def test_combined_scope(full, images, video, expected):
    assert preparation_questions(full=full, images=images, video=video,
                                 can_images=True, can_video=True) == expected


def test_priority_and_exceptions(materials):
    product, draft = materials
    candidates = source_candidates(product)
    assert len(candidates) == 2 and candidates[0]["ref"] == "a"*64
    assert not any("url" in candidate for candidate in candidates)
    default = DraftVideoItem(draft_id="one", bgm_id="builtin:fresh_showcase")
    chosen = choose_material(product, draft, default)
    assert (chosen["preset"], chosen["source_ref"]) == ("clean", "a"*64)
    draft["video_asset_ids"] = ["a"*64]
    assert choose_material(product, draft, default)["status"] == "skipped"
    requested = DraftVideoItem(draft_id="one", image_ids=["shoe", "ice"], audio_mode="mute", remake=True)
    assert choose_material(product, draft, requested)["image_ids"] == ["shoe", "ice"]
    before = selection_snapshot(draft)
    draft["title"] = "换标题"
    draft["pricing"] = {"price": 123}
    assert selection_snapshot(draft) == before
    del draft["sku_items"][1]["overrides"]["video_asset_ids"]
    assert selection_snapshot(draft) != before


def test_candidates_require_a_decision_and_missing_is_not_a_fallback(materials):
    product, draft = materials
    item = DraftVideoItem(draft_id="one", bgm_id="builtin:fresh_showcase")
    product["source"]["source_videos"][0]["position"] = ""
    assert choose_material(product, draft, item)["status"] == "awaiting_selection"
    product["source"]["source_videos"].clear()
    product["source"]["video_pool"] = product["source"]["video_pool"][1:]
    assert [image["id"] for image in available_images(product, draft)] == ["ice", "shoe", "detail"]
    assert choose_material(product, draft, item)["preset"] == "slideshow"
    assert choose_material(product, draft, item.model_copy(update={"image_batch_id": "batch"}))["status"] == "waiting_images"
    with pytest.raises(ValueError, match="源片"):
        choose_material(product, draft, item.model_copy(update={"preset": "clean"}))
    for ids, message in [(["shoe", "missing"], "第 2"), (["copy", "detail"], "重复"), (["size"], "第 1")]:
        with pytest.raises(ValueError, match=message):
            choose_material(product, draft, item.model_copy(update={"image_ids": ids}))


@pytest.mark.parametrize("fields", [
    {"source_ref": "https://localhost/x"}, {"source_ref": "../video.mp4"}, {"masks": []},
    {"image_ids": ["x"] * 13}, {"preset": "slideshow", "source_ref": "a"*64},
    {"preset": "music_only", "image_ids": ["img"]}, {"preset": "clean", "erase_mode": "none"},
    {"preset": "original", "bgm_id": "builtin:x"}, {"preset": "clean", "target_language": "ru"},
    {"preset": "slideshow", "audio_mode": "keep"}, {"image_batch_id": "batch", "image_ids": ["img"]},
    {"preset": "auto", "bgm_id": "file:///tmp/x"}, {"audio_mode": "mute", "bgm_id": "builtin:x"},
])
def test_reject_untrusted_or_conflicting_parameters(fields):
    with pytest.raises(ValidationError):
        DraftVideoItem(draft_id="one", **fields)


def test_wait_receipt_and_project_have_separate_contracts():
    target = WaitVideo(draft_id="one", task_id="f"*32)
    receipt = VideoReceipt(**target.model_dump(), status="no_subtitles", preset="clean", source_ref="a"*64)
    assert not receipt.adopted_sku_ids and not receipt.video_id
    with pytest.raises(ValidationError):
        WaitVideo(**target.model_dump(), preset="auto")
    project = VideoProject(preset="clean", product_id="ice", source_id="a"*64,
                           options={"audio_mode": "mute"}, quality={"passed": True})
    assert project.version == 1 and project.engine_version
    with pytest.raises(ValidationError):
        VideoProject.model_validate({**project.model_dump(), "version": 2})


def test_single_safe_slide_autostarts_and_unverified_material_goes_to_ai(materials):
    product, draft = materials
    item = DraftVideoItem(draft_id="one", preset="slideshow", audio_mode="mute")
    picture = {"id": "ice", "origin": "ai_generated", "target_language": "ru"}
    product["source"]["image_pool"] = [picture]
    selected = choose_material(product, draft, item)
    assert selected["status"] == "waiting_desktop" and selected["image_ids"] == ["ice"]
    picture.update(origin="source", target_language="original")
    check = choose_material(product, draft, item)
    assert check["status"] == "awaiting_selection" and "AI" in check["reason"]
    assert [row["id"] for row in check["candidates"]] == ["ice"]
    assert "请确认" not in check["reason"]


def test_auto_slideshow_opens_with_scene_and_alternates_views_without_reordering_explicit_images(materials):
    product, draft = materials
    roles = ["main", "detail", "detail", "scene", "scene", "material"]
    draft["images"] = [{"asset_id": f"p{i}", "role": role} for i, role in enumerate(roles)]
    product["source"]["image_pool"] = [
        {"id": f"p{i}", "origin": "ai_generated", "target_language": "ru"} for i in range(len(roles))
    ]
    item = DraftVideoItem(draft_id="one", preset="slideshow", audio_mode="mute")
    expected = ["p3", "p0", "p1", "p5", "p4", "p2"]
    assert choose_material(product, draft, item)["image_ids"] == expected
    explicit = item.model_copy(update={"image_ids": ["p1", "p2", "p3"]})
    assert choose_material(product, draft, explicit)["image_ids"] == explicit.image_ids
    product["source"]["image_pool"][3].update(origin="source", target_language="original")
    decision = choose_material(product, draft, item)
    assert decision["status"] == "awaiting_selection"
    assert [row["id"] for row in decision["candidates"]] == expected


def test_scene_outside_draft_does_not_displace_selected_images(materials):
    product, draft = materials
    draft["images"] = [{"asset_id": "ice"}, {"asset_id": "detail"}]
    item = DraftVideoItem(draft_id="one", preset="slideshow", audio_mode="mute")
    assert choose_material(product, draft, item)["image_ids"] == ["ice", "detail", "shoe"]


def test_report_all_invalid_positions_before_retrying_video_selection(materials):
    product, draft = materials
    item = DraftVideoItem(draft_id="one", image_ids=["ice", "other", "shoe", "size", "missing"], audio_mode="mute")
    with pytest.raises(ValueError, match="第 2、4、5 张.*task_id"):
        choose_material(product, draft, item)


@pytest.mark.parametrize("role", ["size", "package"])
def test_multi_sku_specs_and_packing_need_visual_check_unless_requested(materials, role):
    product, draft = materials
    draft["images"][1]["role"] = role
    item = DraftVideoItem(draft_id="one", preset="slideshow", audio_mode="mute")
    decision = choose_material(product, draft, item)
    assert decision["status"] == "awaiting_selection"
    assert "shoe" not in {row["id"] for row in decision["candidates"]}
    explicit = item.model_copy(update={"image_ids": ["shoe", "ice"]})
    assert choose_material(product, draft, explicit)["image_ids"] == explicit.image_ids
    product["source"]["image_pool"] = product["source"]["image_pool"][:1]
    assert [row["id"] for row in choose_material(product, draft, item)["candidates"]] == ["shoe"]


@pytest.mark.parametrize("changes", [
    {"image_id": "other"}, {"w": 0}, {"h": 1.2}, {"x": -0.01}, {"y": 0.3},
    {"x": float("nan")}, {"x": True}, {"path": "/tmp/illegal"},
])
def test_crops_validated_by_manual_and_ai_entry(changes):
    from erp_shared.video_edit import normalize_compose_options

    crop = {"image_id": "ice", "x": 0, "y": 0.2, "w": 1, "h": 0.8, **changes}
    options = {"image_ids": ["ice"], "image_crops": [crop]}
    with pytest.raises(ValueError):
        DraftVideoItem(draft_id="draft", **options)
    with pytest.raises(ValueError):
        normalize_compose_options(options)


def test_empty_crops_allow_automatic_selection():
    from erp_shared.video_edit import normalize_compose_options

    item = DraftVideoItem(draft_id="draft", image_crops=[], audio_mode="mute")
    assert normalize_compose_options(item.model_dump(exclude_none=True)) == normalize_compose_options({"audio_mode": "mute"})


def test_slide_crop_must_belong_to_one_explicit_slide():
    crop = dict(image_id="ice", x=0, y=.2, w=1, h=.8)
    for extra in ({}, {"image_batch_id": "batch"}, {"source_ref": "a"*64}):
        with pytest.raises(ValidationError):
            DraftVideoItem(draft_id="draft", image_crops=[crop], **extra)
    with pytest.raises(ValidationError, match="只能指定一次"):
        DraftVideoItem(draft_id="draft", image_ids=["ice"], image_crops=[crop, crop])
