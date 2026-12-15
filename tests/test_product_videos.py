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


def test_extract_1688_and_api_source_videos(app_dir):
    from erp_web.runtime_units.source_collect_parsers import parse_1688_product
    from erp_web.services.alibaba_product_payload import parse_1688_api_product
    from erp_web.product_model.merge_model import merge_source_partial_result

    html = (
        '<script>window.__INIT_DATA={"data":{"gallery":{"fields":{"subject":"测试风扇",'
        '"mainImage":["https://img.alicdn.com/a.jpg"],'
        '"video":{"videoUrl":"https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1001.mp4",'
        '"coverUrl":"https://img.alicdn.com/cover1.jpg","title":"主图演示.mp4"}}}}};</script>'
        '<div><video poster="https://img.alicdn.com/cover2.jpg" '
        'src="https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1002.mp4" type="video/mp4"></video>'
        '<video src="https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1001.mp4"></video></div>'
    )
    parsed = parse_1688_product({"html": html, "url": "https://detail.1688.com/offer/123.html"})
    videos = parsed["source"]["source_videos"]
    assert [(item["url"], item["position"]) for item in videos] == [
        ("https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1001.mp4", "main"),
        ("https://cloud.video.taobao.com/play/u/1/p/2/e/6/t/1/1002.mp4", "detail"),
    ]
    assert videos[0]["cover_url"] == "https://img.alicdn.com/cover1.jpg"
    assert videos[0]["title"] == "主图演示.mp4"

    api_parsed = parse_1688_api_product(
        {
            "subject": "API 风扇",
            "mainVideo": "//cloud.video.taobao.com/play/u/2/p/2/e/6/t/1/2001.mp4",
            "detailVideo": {"videoUrl": "https://cloud.video.taobao.com/play/u/2/p/2/e/6/t/1/2002.mp4", "title": "细节"},
        },
        "https://detail.1688.com/offer/456.html",
        "456",
    )
    assert [(item["url"], item["position"]) for item in api_parsed["source_videos"]] == [
        ("https://cloud.video.taobao.com/play/u/2/p/2/e/6/t/1/2001.mp4", "main"),
        ("https://cloud.video.taobao.com/play/u/2/p/2/e/6/t/1/2002.mp4", "detail"),
    ]

    ctx = get_context()
    merged = merge_source_partial_result({}, parsed["source"], {"success": True})
    saved = ctx.products.save_product(merged)
    draft_context = ctx.products.draft_product_context(saved)
    assert draft_context["source_videos"] == videos


def _audio_stream_count(path) -> int:
    import json
    raw = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "json", str(path)],
        check=True, capture_output=True,
    )
    return len(json.loads(raw.stdout).get("streams") or [])


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_auto_transcode_and_mute_upload(app_dir, tmp_path):
    ctx = get_context()
    seed(ctx)
    # 构造低于 1080px、60fps 且含音轨的非标准 MP4
    low_res = tmp_path / "low_res.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=blue:s=720x400:r=60",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "0.5", "-c:v", "libx264", "-c:a", "aac", "-shortest", "-y", str(low_res),
        ],
        check=True,
    )
    raw = low_res.read_bytes()

    def upload_once(upload_id: str, audio_mode: str):
        handler = _DummyHandler("/api/video-pool/upload", raw, content_type="video/mp4")
        for field, value in {
            "Product-Id": "video-test", "Filename": quote("演示.mp4"),
            "Upload-Id": upload_id, "Size-Bytes": str(len(raw)), "Offset": "0",
            "Audio-Mode": audio_mode,
        }.items():
            handler.headers["X-Video-" + field] = value
        assert handle_post(handler, handler.path)
        return handler.json_responses[0]

    keep_res, status = upload_once("1" * 32, "keep")
    assert status == 200
    keep_asset = keep_res["video_pool"][0]
    assert keep_asset["width"] == 1080
    assert 20 <= keep_asset["fps"] <= 30
    assert keep_asset["filename"] == "演示.mp4"
    root = ctx.paths.data_dir / "videos"
    assert _audio_stream_count(video_service.video_path(root, keep_asset["id"])) == 1

    mute_res, status = upload_once("2" * 32, "mute")
    assert status == 200
    assert len(mute_res["video_pool"]) == 2
    mute_asset = next(item for item in mute_res["video_pool"] if item["id"] == mute_res["video_id"])
    assert mute_asset["width"] == 1080
    assert mute_asset["filename"] == "演示（静音）.mp4"
    assert _audio_stream_count(video_service.video_path(root, mute_asset["id"])) == 0

    # 合标带音频视频选择静音走无损去音轨快路径
    compliant_audio = tmp_path / "compliant_audio.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=green:s=1080x600:r=25",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=44100",
            "-t", "0.4", "-c:v", "libx264", "-c:a", "aac", "-shortest", "-y", str(compliant_audio),
        ],
        check=True,
    )
    muted_asset = video_service.finalize_video_file(root, compliant_audio, "合标.mp4", audio_mode="mute")
    assert muted_asset["width"] == 1080 and muted_asset["height"] == 600
    assert _audio_stream_count(video_service.video_path(root, muted_asset["id"])) == 0


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_import_source_video_route_security_and_modes(app_dir, tmp_path, monkeypatch):
    import json
    from erp_web.schemas.requests import RequestValidationError

    ctx = get_context()
    source_url = "https://cloud.video.taobao.com/play/u/9/p/2/e/6/t/1/9999.mp4"
    ctx.products.save_product({
        "product_id": "video-test",
        "name": "风扇",
        "source": {"source_videos": [{"url": source_url, "cover_url": "https://img.alicdn.com/c.jpg", "title": "工厂实拍", "position": "main"}]},
        "sku_items": [{"id": "red", "name": "red", "active": True}],
        "drafts": {},
    })

    # 防 SSRF：下载层拒绝私网地址
    with pytest.raises(ValueError, match="本机|非公开|HTTPS"):
        video_service.download_source_video("https://127.0.0.1/test.mp4", tmp_path / "blocked.mp4")

    # 未在当前商品 source_videos 中的链接直接拒绝
    bad_handler = _DummyHandler(
        "/api/video-pool/import-source",
        json.dumps({"product_id": "video-test", "source_url": "https://example.com/other.mp4", "audio_mode": "keep"}).encode(),
    )
    with pytest.raises(RequestValidationError, match="不属于当前采集商品"):
        handle_post(bad_handler, bad_handler.path)

    sample = tmp_path / "remote.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=yellow:s=720x720:r=25",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "0.4", "-c:v", "libx264", "-c:a", "aac", "-shortest", "-y", str(sample),
        ],
        check=True,
    )
    sample_bytes = sample.read_bytes()
    monkeypatch.setattr(video_service, "download_source_video", lambda url, dest, **kw: dest.write_bytes(sample_bytes))

    def call_import(audio_mode: str):
        handler = _DummyHandler(
            "/api/video-pool/import-source",
            json.dumps({"product_id": "video-test", "source_url": source_url, "audio_mode": audio_mode}).encode(),
        )
        assert handle_post(handler, handler.path)
        return handler.json_responses[0]

    keep_res, s1 = call_import("keep")
    mute_res, s2 = call_import("mute")
    mute_again, s3 = call_import("mute")
    assert (s1, s2, s3) == (200, 200, 200)
    assert keep_res["video_id"] != mute_res["video_id"]
    assert mute_again["video_id"] == mute_res["video_id"]
    assert len(mute_again["video_pool"]) == 2
    root = ctx.paths.data_dir / "videos"
    assert _audio_stream_count(video_service.video_path(root, keep_res["video_id"])) == 1
    assert _audio_stream_count(video_service.video_path(root, mute_res["video_id"])) == 0


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_bgm_library_builtin_history_admin_shared_and_file_security(app_dir, tmp_path):
    import json
    import urllib.parse
    from erp_web.http_route_units import static_routes
    from erp_web.schemas.requests import RequestValidationError
    from erp_web.services import video_bgm_service

    ctx = get_context()
    # 生成一段 2 秒测试 WAV 音频
    wav_path = tmp_path / "demo.wav"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi",
            "-i", "sine=frequency=523.25:sample_rate=44100", "-t", "2.0", "-y", str(wav_path),
        ],
        check=True,
    )
    wav_bytes = wav_path.read_bytes()

    # 1. 内置曲目可读取
    initial = video_bgm_service.list_bgm_library(
        ctx.paths.data_dir / "video_bgm",
        shared_root=ctx.shared_paths.data_dir / "video_bgm_builtin",
    )
    assert len(initial["builtin"]) >= 3
    assert initial["history"] == []
    first_builtin_id = initial["builtin"][0]["id"]

    # 2. 用户上传个人历史音频（去重）并可删除，但不能删内置音频
    up_handler = _DummyHandler("/api/video-bgm/upload", wav_bytes, content_type="audio/wav")
    up_handler.headers["X-Bgm-Filename"] = quote("轻音乐A.wav")
    assert handle_post(up_handler, up_handler.path)
    up_res, status = up_handler.json_responses[0]
    assert status == 200
    user_bgm_id = up_res["bgm_id"]
    assert user_bgm_id.startswith("user:")
    assert [item["id"] for item in up_res["history"]] == [user_bgm_id]
    assert up_res["item"]["name"] == "轻音乐A"

    # /file?bgm= 读取与路径穿越拦截
    class _FileProbe:
        def __init__(self):
            self.status = None
            self.headers = {}
            self.body = bytearray()
            self.wfile = self
        def send_response(self, status):
            self.status = status
        def send_header(self, k, v):
            self.headers[k] = v
        def end_headers(self):
            pass
        def write(self, data):
            self.body.extend(data)

    for query, expected_status in [
        (f"bgm={first_builtin_id}", 200),
        (f"bgm={user_bgm_id}", 200),
        ("bgm=builtin:../manifest", 404),
        ("bgm=user:invalid", 404),
    ]:
        probe = _FileProbe()
        static_routes.serve_file(
            probe,
            urllib.parse.urlsplit("/file?" + query),
            (ctx.paths.images_dir,),
            video_root=ctx.paths.data_dir / "videos",
            bgm_root=ctx.paths.data_dir / "video_bgm",
            shared_bgm_root=ctx.shared_paths.data_dir / "video_bgm_builtin",
        )
        assert probe.status == expected_status

    # 普通删除接口拒绝删除内置曲目
    del_builtin = _DummyHandler("/api/video-bgm/remove", json.dumps({"bgm_id": first_builtin_id}).encode())
    with pytest.raises(RequestValidationError, match="不可删除"):
        handle_post(del_builtin, del_builtin.path)

    # 3. 管理员上传共享系统内置音源，进入 builtin 分组并允许管理员删除
    admin_up = _DummyHandler("/api/video-bgm/builtin/upload", wav_bytes, content_type="audio/wav")
    admin_up.headers["X-Bgm-Filename"] = quote("企业专属配乐.wav")
    assert handle_post(admin_up, admin_up.path)
    admin_res, status = admin_up.json_responses[0]
    assert status == 200
    shared_id = admin_res["bgm_id"]
    assert shared_id.startswith("shared:")
    assert admin_res["builtin"][0]["id"] == shared_id
    assert admin_res["builtin"][0]["removable"] is True

    # 普通删除接口同样禁止删除管理员共享音源
    del_shared_as_user = _DummyHandler("/api/video-bgm/remove", json.dumps({"bgm_id": shared_id}).encode())
    with pytest.raises(RequestValidationError, match="不可删除"):
        handle_post(del_shared_as_user, del_shared_as_user.path)

    # 管理员删除共享音源成功，但不能删除随版本默认曲目
    admin_del_default = _DummyHandler("/api/video-bgm/builtin/remove", json.dumps({"bgm_id": first_builtin_id}).encode())
    with pytest.raises(RequestValidationError, match="不可删除"):
        handle_post(admin_del_default, admin_del_default.path)

    admin_del = _DummyHandler("/api/video-bgm/builtin/remove", json.dumps({"bgm_id": shared_id}).encode())
    assert handle_post(admin_del, admin_del.path)
    after_admin_del, status = admin_del.json_responses[0]
    assert status == 200
    assert all(item["id"] != shared_id for item in after_admin_del["builtin"])

    # 删除用户历史音源
    del_user = _DummyHandler("/api/video-bgm/remove", json.dumps({"bgm_id": user_bgm_id}).encode())
    assert handle_post(del_user, del_user.path)
    after_del, status = del_user.json_responses[0]
    assert status == 200
    assert after_del["history"] == []


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_replace_bgm_for_source_upload_and_pool_reprocess(app_dir, tmp_path, monkeypatch):
    import json

    ctx = get_context()
    source_url = "https://cloud.video.taobao.com/play/u/9/p/2/e/6/t/1/8888.mp4"
    ctx.products.save_product({
        "product_id": "video-test",
        "name": "风扇",
        "source": {"source_videos": [{"url": source_url, "title": "商品展示", "position": "main"}]},
        "sku_items": [{"id": "red", "name": "red", "active": True}],
        "drafts": {},
    })

    # 生成 720x400 带原声源视频（验证转码+配乐）
    src_mp4 = tmp_path / "src.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=navy:s=720x400:r=25",
            "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100",
            "-t", "1.2", "-c:v", "libx264", "-c:a", "aac", "-shortest", "-y", str(src_mp4),
        ],
        check=True,
    )
    src_bytes = src_mp4.read_bytes()
    monkeypatch.setattr(video_service, "download_source_video", lambda url, dest, **kw: dest.write_bytes(src_bytes))

    # 1. 源视频导入并配内置音乐
    imp = _DummyHandler(
        "/api/video-pool/import-source",
        json.dumps({"product_id": "video-test", "source_url": source_url, "audio_mode": "replace_bgm", "bgm_id": "builtin:warm_epiano"}).encode(),
    )
    assert handle_post(imp, imp.path)
    imp_res, s1 = imp.json_responses[0]
    assert s1 == 200
    bgm_video = imp_res["video_pool"][0]
    assert bgm_video["width"] == 1080
    assert "配乐-温暖电钢琴" in bgm_video["filename"]
    root = ctx.paths.data_dir / "videos"
    assert _audio_stream_count(video_service.video_path(root, bgm_video["id"])) == 1

    # 2. 视频池已有视频二次处理：静音与换另一首内置音乐（不破坏原视频）
    orig_bytes = video_service.video_path(root, bgm_video["id"]).read_bytes()
    re_mute = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({"product_id": "video-test", "video_id": bgm_video["id"], "audio_mode": "mute"}).encode(),
    )
    assert handle_post(re_mute, re_mute.path)
    mute_res, s2 = re_mute.json_responses[0]
    assert s2 == 200
    assert _audio_stream_count(video_service.video_path(root, mute_res["video_id"])) == 0
    assert video_service.video_path(root, bgm_video["id"]).read_bytes() == orig_bytes

    re_bgm = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": mute_res["video_id"],
            "audio_mode": "replace_bgm",
            "bgm_id": "builtin:fresh_showcase",
        }).encode(),
    )
    assert handle_post(re_bgm, re_bgm.path)
    bgm2_res, s3 = re_bgm.json_responses[0]
    assert s3 == 200
    bgm2 = next(item for item in bgm2_res["video_pool"] if item["id"] == bgm2_res["video_id"])
    assert bgm2["filename"] == "商品展示（配乐-轻快展示）.mp4"
    assert _audio_stream_count(video_service.video_path(root, bgm2["id"])) == 1

    # 3. 手动上传直接带 replace_bgm + bgm_id
    up = _DummyHandler("/api/video-pool/upload", src_bytes, content_type="video/mp4")
    for field, value in {
        "Product-Id": "video-test", "Filename": quote("本地实拍.mp4"),
        "Upload-Id": "9" * 32, "Size-Bytes": str(len(src_bytes)), "Offset": "0",
        "Audio-Mode": "replace_bgm", "Bgm-Id": quote("builtin:calm_ambient"),
    }.items():
        up.headers["X-Video-" + field] = value
    assert handle_post(up, up.path)
    up_res, s4 = up.json_responses[0]
    assert s4 == 200
    up_asset = next(item for item in up_res["video_pool"] if item["id"] == up_res["video_id"])
    assert up_asset["filename"] == "本地实拍（配乐-静谧氛围）.mp4"
    assert _audio_stream_count(video_service.video_path(root, up_asset["id"])) == 1


def test_builtin_bgm_endpoints_require_admin_role():
    import urllib.parse
    from contextlib import ExitStack
    from types import SimpleNamespace
    from erp_web.services import account_request
    from erp_web.services.account_service import AccountError

    session = SimpleNamespace(
        user={"id": "u1", "role": "user", "status": "enabled"},
        csrf_token="csrf-ok",
    )
    runtime = SimpleNamespace(
        store=SimpleNamespace(session=lambda cookie: session),
        root=SimpleNamespace(),
        context_for=lambda user: SimpleNamespace(),
    )
    for path in ("/api/video-bgm/builtin/upload", "/api/video-bgm/builtin/remove"):
        handler = SimpleNamespace(
            command="POST",
            path=path,
            headers={"Cookie": "sid=abc", "X-CSRF-Token": "csrf-ok"},
            server=SimpleNamespace(account_runtime=runtime),
        )
        with ExitStack() as stack, pytest.raises(AccountError) as exc_info:
            account_request._authenticate(handler, stack, ())
        assert exc_info.value.status_code == 403
        assert exc_info.value.error_code == "FORBIDDEN"



