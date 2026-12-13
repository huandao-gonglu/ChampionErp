"""视频上传、草稿引用和发布交付回归。"""
import hashlib
import shutil
import subprocess
from copy import deepcopy
from urllib.parse import quote

import pytest

from erp_web.context import get_context
from erp_web.http_route_units.image_routes import handle_post
from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.product_model.video_model import PENDING_VIDEO, validate_video_bindings
from erp_web.runtime_units.publish_videos import materialize_yandex_videos
from erp_web.services import video_service, s3_image_storage
from tests.image_hosting_test_utils import FakeS3, configure
from tests.test_draft_transfer import _DummyHandler


def seed(context):
    return context.products.save_product({
        "product_id": "video-test", "name": "风扇", "source": {},
        "sku_items": [{"id": key, "name": key, "active": True} for key in ("red", "blue", "green")],
        "drafts": {"yandex": {"draft_id": "video-draft", "platform": "yandex", "enabled": True, "title": "风扇",
                              "site": "global", "sku_items": [{"sku_id": key, "selected": True}
                                                            for key in ("red", "blue", "green")]}},
    })


def test_draft_pool_and_sku_overrides(app_dir):
    ctx = get_context()
    original = seed(ctx)
    common, blue = "a"*64, "b"*64
    for key in (common, blue, common):
        result = ctx.products.update_video_pool("video-test", asset={"id": key})
    assert [item["id"] for item in result["video_pool"]] == [common, blue]
    original["source"]["video_pool"] = [{"id": "forged"}]
    original["drafts"] = {}
    ctx.products.save_product(original)
    data, error, _ = ctx.products.load_draft_content("video-draft")
    assert not error
    assert data["product"]["source"]["video_pool"] == result["video_pool"]
    draft = data["draft"]
    draft["video_asset_ids"] = [common]
    draft["sku_items"][1]["overrides"]["video_asset_ids"] = [blue]
    draft["sku_items"][2]["overrides"]["video_asset_ids"] = []
    _, error, status = ctx.products.save_draft_content(draft)
    assert (status, error) == (200, None)
    reloaded, _, _ = ctx.products.load_draft_content("video-draft")
    assert reloaded["draft"]["video_asset_ids"] == [common]
    assert [row["overrides"].get("video_asset_ids") for row in reloaded["draft"]["sku_items"]] == [None, [blue], []]
    for key in (common, blue):
        with pytest.raises(ValueError, match="草稿引用"):
            ctx.products.update_video_pool("video-test", remove_id=key)
    for invalid in ([common, common], ["f"*64], "x", None, list(range(7))):
        with pytest.raises(ValueError):
            validate_video_bindings(data["product"], {**draft, "video_asset_ids": invalid})


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_mp4_http_upload_and_poster(app_dir, tmp_path, monkeypatch):
    ctx = get_context()
    seed(ctx)
    path = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=1080x600:r=25",
                    "-t", "0.4", "-c:v", "libx264", "-y", str(path)], check=True)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(video_service, "CHUNK_BYTES", 1024)
    for pos in [0, *range(0, len(raw), 1024)]:
        handler = _DummyHandler("/api/video-pool/upload", raw[pos:pos+1024], content_type="video/mp4")
        for field, value in {"Product-Id": "video-test", "Filename": quote("风扇.mp4"), "Upload-Id": "a"*32,
                             "Size-Bytes": str(len(raw)), "Offset": str(pos)}.items():
            handler.headers["X-Video-" + field] = value
        assert handle_post(handler, handler.path)
        result, status = handler.json_responses[0]
        assert status == 200
    assert result["video_id"] == digest
    assert result["video_pool"][0]["width"] == 1080
    assert result["video_pool"][0]["filename"] == "风扇.mp4"
    root = ctx.paths.data_dir / "videos"
    assert video_service.video_path(root, digest).read_bytes() == raw
    assert video_service.video_path(root, digest, poster=True).read_bytes().startswith(b"\xff\xd8")
    from erp_web.services import draft_transfer_service, product_transfer_service
    from erp_web.db import ErpDatabase
    from erp_web.stores.product_store import ProductStore
    target = tmp_path / "target"
    target.mkdir()
    store = ProductStore(ErpDatabase(target / "test.sqlite"))
    archive = product_transfer_service.export_products_archive(ctx.products, ctx.paths.app_dir, ["video-test"])[0]
    imported = product_transfer_service.import_products_archive(store, target, archive)
    saved = store.find_indexed_product(imported["importedIds"][0])
    assert saved["source"]["video_pool"] == result["video_pool"]
    assert video_service.video_path(target / "data/videos", digest).read_bytes() == raw
    draft = ctx.products.draft_record("video-draft")
    draft["sku_items"][0]["overrides"]["video_asset_ids"] = [digest]
    assert ctx.products.save_draft_content(draft)[2] == 200
    archive = draft_transfer_service.export_drafts_archive(ctx.products, ctx.paths.app_dir, ["video-draft"])[0]
    imported = draft_transfer_service.import_drafts_archive(store, target, archive)
    saved, _, _ = store.load_draft_content(imported["importedDraftIds"][0])
    assert saved["draft"]["sku_items"][0]["overrides"]["video_asset_ids"] == [digest]
    assert saved["product"]["source"]["video_pool"] == result["video_pool"]
    draft = ctx.products.draft_record("video-draft")
    draft["sku_items"][0]["overrides"].clear()
    assert ctx.products.save_draft_content(draft)[2] == 200
    assert not ctx.products.update_video_pool("video-test", remove_id=digest)["video_pool"]


def test_materialization_uses_one_stream_for_shared_videos(app_dir, monkeypatch):
    ctx = get_context()
    configure(ctx)
    s3 = FakeS3(monkeypatch)
    def transport(request, **kw):
        if request.method == "PUT":
            assert hasattr(request.data, "read")
            request.data = request.data.read()
        return s3.open(request, **kw)
    monkeypatch.setattr(s3_image_storage, "safe_image_urlopen", transport)
    raw = b"v" * (21 * 1024 * 1024)
    digest = hashlib.sha256(raw).hexdigest()
    path = video_service.video_path(ctx.paths.data_dir / "videos", digest)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    product = {"source": {"video_pool": [{"id": digest}]}}
    payload = {"kind": "sku_group", "items": [
        {"fingerprint": str(i), "payload": {"catalog": {"offer": offer}}} for i, offer in enumerate([
            {"videos": [PENDING_VIDEO + digest]}, {"videos": [PENDING_VIDEO + digest]}, {}])]}
    original = deepcopy(payload)
    result = materialize_yandex_videos(payload, product)
    assert payload == original
    assert len(s3.uploads) == 1 and s3.uploads[0]["body"] == raw
    assert result["items"][2] == original["items"][2]
    for index in range(2):
        row = result["items"][index]
        assert row["fingerprint"] == str(index)
        assert row["payload"]["catalog"]["offer"]["videos"][0].endswith(f"/videos/{digest[:2]}/{digest}.mp4")
    assert materialize_yandex_videos(payload, product) == result
    assert len(s3.uploads) == 1
    path.write_bytes(b"changed")
    with pytest.raises(PublishAdapterError, match="已变化"):
        materialize_yandex_videos(payload, product)


def test_online_video_states_are_display_only():
    from tests.test_yandex_online_sync import Platform, adapter
    platform = Platform(2)
    platform.rows[0]["offer"]["mediaFiles"] = {"videos": [
        {"uploadState": status, "url": "https://example.test/video.mp4"}
        for status in ("UPLOADING", "UPLOADED", "FAILED")
    ]}
    listing = adapter(platform).read("sku-0")
    assert listing.content["video_states"] == ["UPLOADING", "UPLOADED", "FAILED"]
    assert "video_states" not in listing.capabilities["content"].fields
