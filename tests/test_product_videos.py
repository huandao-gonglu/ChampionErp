"""视频上传、草稿引用和发布交付回归。"""
import hashlib
import shutil
import socket
import ssl
import subprocess
from copy import deepcopy
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from erp_web.context import get_context
from erp_web.http_route_units.image_routes import handle_post
from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.product_model.video_model import PENDING_VIDEO, validate_video_bindings
from erp_web.runtime_units.publish_videos import materialize_yandex_videos
from erp_web.services import video_service, s3_image_storage
from desktop_runtime.video import engine
from tests.image_hosting_test_utils import FakeS3, configure
from tests.test_draft_transfer import _DummyHandler


@pytest.fixture
def video_client(tmp_path):
    from tests.video_desktop_client import connected_video_client
    with connected_video_client(get_context(), tmp_path / "local") as calls:
        yield calls


def _video_response(handler):
    """与网页一致。短任务可以直接返回视频，长任务从原编号续读并核对入池结果。"""
    from erp_web.schemas.business_data import VideoTaskParameters
    from erp_web.services.video_jobs import _wait
    from erp_web.services.video_projects import task_view
    from erp_web.stores.video_job_store import VideoJobStore

    response, status = handler.json_responses[0]
    if status == 200 and response.get("task_id") and not response.get("video_id"):
        ctx = get_context()
        task = _wait(VideoJobStore(ctx.paths.data_dir), response["task_id"], 25)
        assert task.get("video_id"), (task["status"], task.get("reason"))
        response = task_view(ctx, VideoTaskParameters(product_id=task["product_id"], task_id=task["task_id"]))
    return response, status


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


@pytest.mark.usefixtures("video_client")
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
        result, status = _video_response(handler)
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


@pytest.mark.usefixtures("video_client")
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
        return _video_response(handler)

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
    muted_asset = engine.finalize_video_file(root, compliant_audio, "合标.mp4", audio_mode="mute")
    assert muted_asset["width"] == 1080 and muted_asset["height"] == 600
    assert _audio_stream_count(video_service.video_path(root, muted_asset["id"])) == 0


def test_source_video_tls_uses_bundled_roots_and_rejects_invalid_certificates(tmp_path, monkeypatch):
    # 模拟没有构建机证书目录的安装版，保留真实 SSLContext 以验证实际加载的根证书。
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert not context.get_ca_certs()
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    raw = Mock()
    connect = Mock(return_value=raw)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
    ])
    monkeypatch.setattr(socket, "create_connection", connect)
    invalid = ssl.SSLCertVerificationError("测试证书域名不匹配")
    handshake = Mock(side_effect=invalid)
    monkeypatch.setattr(context, "wrap_socket", handshake)

    target = tmp_path / "source.mp4"
    with pytest.raises(ValueError, match="证书验证失败") as failed:
        engine.download_source_video("https://video.example.com/source.mp4", target)
    assert failed.value.__cause__ is invalid
    assert context.get_ca_certs()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert connect.call_count == 1 and connect.call_args.args[0] == ("93.184.216.34", 443)
    handshake.assert_called_once_with(raw, server_hostname="video.example.com")
    raw.close.assert_called_once()
    assert not target.exists()


def test_source_video_missing_bundle_reports_installation_error(tmp_path, monkeypatch):
    monkeypatch.setattr(engine.certifi, "where", lambda: str(tmp_path / "missing.pem"))
    with pytest.raises(ValueError, match="根证书文件缺失或损坏"):
        engine.download_source_video("https://video.example.com/source.mp4", tmp_path / "source.mp4")


@pytest.mark.usefixtures("video_client")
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
        engine.download_source_video("https://127.0.0.1/test.mp4", tmp_path / "blocked.mp4")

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
    monkeypatch.setattr(engine, "download_source_video", lambda url, dest, **kw: dest.write_bytes(sample_bytes))

    def call_import(audio_mode: str):
        handler = _DummyHandler(
            "/api/video-pool/import-source",
            json.dumps({"product_id": "video-test", "source_url": source_url, "audio_mode": audio_mode}).encode(),
        )
        assert handle_post(handler, handler.path)
        return _video_response(handler)

    keep_res, s1 = call_import("keep")
    mute_res, s2 = call_import("mute")
    mute_again, s3 = call_import("mute")
    assert (s1, s2, s3) == (200, 200, 200)
    assert keep_res["video_id"] != mute_res["video_id"]
    assert mute_again["video_id"] == mute_res["video_id"]
    assert len(mute_again["video_pool"]) == 2
    assert all(item.get("source_url") == source_url for item in mute_again["video_pool"])
    root = ctx.paths.data_dir / "videos"
    assert _audio_stream_count(video_service.video_path(root, keep_res["video_id"])) == 1
    assert _audio_stream_count(video_service.video_path(root, mute_res["video_id"])) == 0


@pytest.mark.usefixtures("video_client")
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


@pytest.mark.usefixtures("video_client")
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
    monkeypatch.setattr(engine, "download_source_video", lambda url, dest, **kw: dest.write_bytes(src_bytes))

    # 1. 源视频导入并配内置音乐
    imp = _DummyHandler(
        "/api/video-pool/import-source",
        json.dumps({"product_id": "video-test", "source_url": source_url, "audio_mode": "replace_bgm", "bgm_id": "builtin:warm_epiano"}).encode(),
    )
    assert handle_post(imp, imp.path)
    imp_res, s1 = _video_response(imp)
    assert s1 == 200
    bgm_video = next(item for item in imp_res["video_pool"] if item["id"] == imp_res["video_id"])
    assert bgm_video["width"] == 1080
    assert bgm_video["source_url"] == source_url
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
    mute_res, s2 = _video_response(re_mute)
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
    bgm2_res, s3 = _video_response(re_bgm)
    assert s3 == 200
    bgm2 = next(item for item in bgm2_res["video_pool"] if item["id"] == bgm2_res["video_id"])
    assert bgm2["filename"] == "商品展示（配乐-轻快展示）.mp4"
    assert bgm2["source_url"] == source_url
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
    up_res, s4 = _video_response(up)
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


@pytest.mark.usefixtures("video_client")
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_reprocess_video_visual_masks_crop_subtitles_and_validation(app_dir, tmp_path):
    import json

    ctx = get_context()
    seed(ctx)
    src_mp4 = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=1080x1080:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-y", str(src_mp4),
        ],
        check=True,
    )
    root = ctx.paths.data_dir / "videos"
    orig_asset = engine.finalize_video_file(root, src_mp4, "1688原视频.mp4")
    ctx.products.update_video_pool("video-test", asset=orig_asset)
    orig_bytes = video_service.video_path(root, orig_asset["id"]).read_bytes()

    # 1. audio_mode=keep 且无画面修改时拒绝
    from erp_web.schemas.requests import RequestValidationError
    noop = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({"product_id": "video-test", "video_id": orig_asset["id"], "audio_mode": "keep"}).encode(),
    )
    with pytest.raises(RequestValidationError, match="请至少选择一项音频或画面处理"):
        handle_post(noop, noop.path)

    # 2. 非法裁剪和非法时间段校验
    bad_crop = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig_asset["id"],
            "audio_mode": "keep",
            "crop": {"top": 0.45, "bottom": 0.45},
        }).encode(),
    )
    with pytest.raises(RequestValidationError, match="80%"):
        handle_post(bad_crop, bad_crop.path)

    bad_time = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig_asset["id"],
            "audio_mode": "keep",
            "masks": [{"x": 0.1, "y": 0.8, "w": 0.8, "h": 0.12, "style": "blur", "start_sec": 1.5, "end_sec": 1.0}],
        }).encode(),
    )
    with pytest.raises(RequestValidationError, match="结束时间"):
        handle_post(bad_time, bad_time.path)

    # 3. 完整组合：5种打码样式(含羽化周围像素补齐 inpaint 与时间段) + 边缘裁剪 + 俄语/西语自动消字替换字幕 + 保留原声
    edit_req = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig_asset["id"],
            "audio_mode": "keep",
            "masks": [
                {"x": 0.05, "y": 0.80, "w": 0.90, "h": 0.14, "style": "inpaint", "strength": 2},
                {"x": 0.05, "y": 0.62, "w": 0.40, "h": 0.10, "style": "blur", "strength": 2},
                {"x": 0.05, "y": 0.05, "w": 0.35, "h": 0.10, "style": "mosaic", "strength": 3, "start_sec": 0.2, "end_sec": 1.2},
                {"x": 0.60, "y": 0.05, "w": 0.30, "h": 0.10, "style": "solid", "color": "#112233", "opacity": 0.85},
                {"x": 0.75, "y": 0.85, "w": 0.20, "h": 0.10, "style": "delogo", "start_sec": 0.0, "end_sec": 1.0},
            ],
            "crop": {"bottom": 0.12, "top": 0.02, "left": 0.1, "right": 0.1},
            "subtitles": [
                {
                    "text": "Быстрая доставка · 100% качество",
                    "x": 0.12, "y": 0.72, "w": 0.76, "h": 0.14,
                    "bg_style": "outline", "erase_mode": "inpaint", "start_sec": 0.0, "end_sec": 0.7,
                },
                {
                    "text": "Envío rápido ¡Oferta!",
                    "x": 0.15, "y": 0.68, "w": 0.7, "h": 0.14,
                    "bg_style": "outline", "erase_mode": "blur", "start_sec": 0.7, "end_sec": 1.3,
                },
                {
                    "text": "Гарантия 1 год",
                    "x": 0.15, "y": 0.68, "w": 0.7, "h": 0.14,
                    "bg_style": "outline", "erase_mode": "mosaic", "start_sec": 1.3, "end_sec": 1.7,
                },
                {
                    "text": "Хит сезона",
                    "x": 0.15, "y": 0.68, "w": 0.7, "h": 0.14,
                    "bg_style": "outline", "erase_mode": "solid", "start_sec": 1.7, "end_sec": 2.0,
                },
            ],
        }).encode(),
    )
    assert handle_post(edit_req, edit_req.path)
    edit_res, status_ok = _video_response(edit_req)
    assert status_ok == 200
    assert edit_res["video_id"] != orig_asset["id"]
    edited = next(item for item in edit_res["video_pool"] if item["id"] == edit_res["video_id"])
    assert edited["filename"] == "1688原视频（打码-裁剪-字幕）.mp4"
    assert max(edited["width"], edited["height"]) == 1080
    assert edited["width"] % 2 == 0 and edited["height"] % 2 == 0
    assert edited["width"] < edited["height"]
    assert 1.8 <= edited["duration"] <= 2.2
    assert _audio_stream_count(video_service.video_path(root, edited["id"])) == 1
    assert video_service.video_path(root, orig_asset["id"]).read_bytes() == orig_bytes

    # 4. 纯「一键去字幕」（仅 inpaint 周边像素补齐，不叠新字幕），验证文件名标记与完整时长不截断
    erase_only_req = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig_asset["id"],
            "audio_mode": "keep",
            "masks": [
                {"x": 0.1, "y": 0.76, "w": 0.8, "h": 0.14, "style": "inpaint", "start_sec": 0.2, "end_sec": 1.8},
            ],
        }).encode(),
    )
    assert handle_post(erase_only_req, erase_only_req.path)
    erase_res, status_erase = _video_response(erase_only_req)
    assert status_erase == 200
    erased = next(item for item in erase_res["video_pool"] if item["id"] == erase_res["video_id"])
    assert erased["filename"] == "1688原视频（去字幕）.mp4"
    assert 1.8 <= erased["duration"] <= 2.2


@pytest.mark.usefixtures("video_client")
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_compose_images_video_route_and_modes(app_dir, tmp_path):
    import json
    from PIL import Image, ImageDraw

    ctx = get_context()
    img_dir = ctx.paths.data_dir / "images" / "video-test"
    img_dir.mkdir(parents=True, exist_ok=True)

    specs = [
        ("img-1", "p1.jpg", (800, 1200), "RGB", (220, 90, 70)),
        ("img-2", "p2.jpg", (1200, 800), "RGB", (70, 140, 220)),
        ("img-3", "p3.png", (900, 900), "RGBA", (60, 180, 120, 230)),
    ]
    pool_entries = []
    for image_id, fname, size, mode, color in specs:
        target = img_dir / fname
        im = Image.new(mode, size, color)
        ImageDraw.Draw(im).rectangle([80, 80, size[0] - 80, size[1] - 80], fill=(255, 255, 255))
        im.save(target)
        pool_entries.append({
            "id": image_id,
            "path": str(target.relative_to(ctx.paths.app_dir)),
            "width": size[0],
            "height": size[1],
        })

    ctx.products.save_product({
        "product_id": "video-test",
        "name": "便携风扇",
        "source": {"image_pool": pool_entries},
        "sku_items": [{"id": "red", "name": "red", "active": True}],
        "drafts": {},
    })

    # 1. 越权/非法图片 ID 与空列表校验
    from erp_web.schemas.requests import RequestValidationError
    bad_foreign = _DummyHandler(
        "/api/video-pool/compose-images",
        json.dumps({"product_id": "video-test", "image_ids": ["not-in-product"]}).encode(),
    )
    with pytest.raises(RequestValidationError, match="不属于当前商品"):
        handle_post(bad_foreign, bad_foreign.path)

    bad_empty = _DummyHandler(
        "/api/video-pool/compose-images",
        json.dumps({"product_id": "video-test", "image_ids": []}).encode(),
    )
    with pytest.raises(RequestValidationError):
        handle_post(bad_empty, bad_empty.path)

    # 2. 3张不同比例图 + ken_burns + fade + blur_fill + 俄语字幕 + 内置 BGM
    compose_bgm = _DummyHandler(
        "/api/video-pool/compose-images",
        json.dumps({
            "product_id": "video-test",
            "image_ids": ["img-1", "img-2", "img-3"],
            "aspect_ratio": "1:1",
            "seconds_per_image": 2.5,
            "transition": "fade",
            "motion": "ken_burns",
            "fit_mode": "blur_fill",
            "audio_mode": "replace_bgm",
            "bgm_id": "builtin:fresh_showcase",
            "subtitles": [{"text": "Новинка 2026 · Быстрая доставка", "position": "bottom", "bg_style": "bar"}],
        }).encode(),
    )
    assert handle_post(compose_bgm, compose_bgm.path)
    res1, st1 = _video_response(compose_bgm)
    assert st1 == 200
    v1 = next(item for item in res1["video_pool"] if item["id"] == res1["video_id"])
    assert v1["width"] == 1080 and v1["height"] == 1080
    assert 6.0 <= v1["duration"] <= 7.0
    assert "便携风扇-图集展示（配乐-轻快展示）" in v1["filename"]
    root = ctx.paths.data_dir / "videos"
    assert _audio_stream_count(video_service.video_path(root, v1["id"])) == 1
    assert video_service.video_path(root, v1["id"], poster=True).is_file()

    # 3. 单张图 + 9:16 竖屏 + static + none + white_pad + 静音
    compose_vertical = _DummyHandler(
        "/api/video-pool/compose-images",
        json.dumps({
            "product_id": "video-test",
            "image_ids": ["img-3"],
            "aspect_ratio": "9:16",
            "seconds_per_image": 2.0,
            "transition": "none",
            "motion": "static",
            "fit_mode": "white_pad",
            "audio_mode": "mute",
            "filename": "竖屏卖点展示",
        }).encode(),
    )
    assert handle_post(compose_vertical, compose_vertical.path)
    res2, st2 = _video_response(compose_vertical)
    assert st2 == 200
    v2 = next(item for item in res2["video_pool"] if item["id"] == res2["video_id"])
    assert v2["width"] == 1080 and v2["height"] == 1920
    assert v2["filename"] == "竖屏卖点展示（静音）.mp4"
    assert _audio_stream_count(video_service.video_path(root, v2["id"])) == 0


def test_video_inpaint_stroke_mask_temporal_borrowing_and_antighost():
    import cv2
    import numpy as np
    from desktop_runtime.video.inpaint import inpaint_frame_sequence

    # 构造带真实高频颗粒 + 对角斜线的 460x380 大画布，模拟雪地/纹理场景
    rng = np.random.default_rng(42)
    big_h, big_w = 380, 460
    canvas = np.full((big_h, big_w, 3), 208, dtype=np.uint8)
    noise = rng.integers(-28, 29, size=(big_h, big_w, 1), dtype=np.int16)
    canvas = np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    # 画多条清晰背景纹理与斜线，便于特征配准与还原度验收
    for gx in range(20, big_w, 38):
        cv2.circle(canvas, (gx, (gx * 3) % big_h), 7, (110, 145, 180), -1)
    cv2.line(canvas, (90, 0), (260, big_h - 1), (25, 25, 25), 3)
    cv2.line(canvas, (300, 0), (390, big_h - 1), (80, 120, 60), 3)

    w, h = 320, 220
    box = {"x": 0.15, "y": 0.58, "w": 0.70, "h": 0.24, "strength": 2}
    bx, by = int(round(box["x"] * w)), int(round(box["y"] * h))
    bw, bh = int(round(box["w"] * w)), int(round(box["h"] * h))

    def burn_text(frame: np.ndarray) -> np.ndarray:
        out = frame.copy()
        cv2.putText(out, "SUBTITLE", (bx + 18, by + bh - 12), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (12, 12, 12), 3, cv2.LINE_AA)
        return out

    # 1. 移动镜头：平滑平移 21 帧，硬字幕固定压在画面中下部 -> 跨帧对齐借真像素还原
    moving_gt: list[np.ndarray] = []
    moving_sub: list[np.ndarray] = []
    for i in range(21):
        ox = 10 + i * 3
        oy = 8 + i * 6
        crop = canvas[oy : oy + h, ox : ox + w].copy()
        moving_gt.append(crop)
        moving_sub.append(burn_text(crop))

    moving_out = inpaint_frame_sequence(moving_sub, [box], fps=25.0)
    orig_err = float(np.mean(np.abs(moving_sub[10][by : by + bh, bx : bx + bw].astype(np.float32) - moving_gt[10][by : by + bh, bx : bx + bw].astype(np.float32))))
    restored_err = float(np.mean(np.abs(moving_out[10][by : by + bh, bx : bx + bw].astype(np.float32) - moving_gt[10][by : by + bh, bx : bx + bw].astype(np.float32))))
    assert orig_err > 15.0
    assert restored_err < 3.5  # 跨帧借真像素应几乎无损还原雪地纹理与斜线

    # 2. 静止机位 + 分段字幕（仅中间 0.20s~0.60s 有字）：自动从字幕前后干净帧零损耗直借真像素
    base = canvas[40 : 40 + h, 40 : 40 + w].copy()
    timed_frames = [burn_text(base) if 5 <= i <= 15 else base.copy() for i in range(21)]
    timed_out = inpaint_frame_sequence(
        timed_frames,
        [{**box, "start_sec": 0.20, "end_sec": 0.60}],
        fps=25.0,
    )
    timed_err = float(np.mean(np.abs(timed_out[10][by : by + bh, bx : bx + bw].astype(np.float32) - base[by : by + bh, bx : bx + bw].astype(np.float32))))
    assert timed_err < 1.5

    # 3. 完全静止机位 + 全程字幕（无干净供体）：精准笔画抠除 + OpenCV 修补，保留大量原始未动背景像素（非整框毛玻璃）
    static_frames = [burn_text(base) for _ in range(5)]
    static_out = inpaint_frame_sequence(static_frames, [box], fps=25.0)
    box_orig = static_frames[2][by : by + bh, bx : bx + bw]
    box_res = static_out[2][by : by + bh, bx : bx + bw]
    box_gt = base[by : by + bh, bx : bx + bw]
    untouched_ratio = float(np.mean(np.all(box_res == box_orig, axis=-1)))
    assert untouched_ratio > 0.45
    static_orig_err = float(np.mean(np.abs(box_orig.astype(np.float32) - box_gt.astype(np.float32))))
    static_res_err = float(np.mean(np.abs(box_res.astype(np.float32) - box_gt.astype(np.float32))))
    assert static_res_err < static_orig_err * 0.45

    # 4. 切镜防重影校验：前后帧变成完全不相关的深蓝画面时，不得把深蓝错帧贴到浅色目标帧里
    wrong_scene = np.full((h, w, 3), (180, 20, 10), dtype=np.uint8)
    cut_frames = [wrong_scene.copy() for _ in range(5)] + [burn_text(base)] + [wrong_scene.copy() for _ in range(5)]
    cut_out = inpaint_frame_sequence(cut_frames, [{**box, "start_sec": 0.18, "end_sec": 0.22}], fps=25.0)
    cut_box = cut_out[5][by : by + bh, bx : bx + bw]
    # 若错借深蓝帧，R 通道均值会暴跌至 <60；通过防重影校验后 R 通道应保持在浅色背景范围 (>160)
    assert float(np.mean(cut_box[:, :, 2])) > 160.0

    # 5. 剪映/1688 实色白底黑字字幕条（带 1px 深灰边框）应整条底条连同边框一起抹除，不留白条残余
    green_bg = np.full((h, w, 3), (75, 130, 82), dtype=np.uint8)
    pill_frame = green_bg.copy()
    cv2.rectangle(pill_frame, (bx - 4, by + 6), (bx + bw + 4, by + bh - 6), (255, 255, 255), -1)
    cv2.rectangle(pill_frame, (bx - 4, by + 6), (bx + bw + 4, by + bh - 6), (55, 55, 55), 1)
    cv2.putText(pill_frame, "SUBTITLE", (bx + 18, by + bh - 14), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (12, 12, 12), 3, cv2.LINE_AA)
    pill_out = inpaint_frame_sequence([pill_frame.copy() for _ in range(3)], [box], fps=25.0)
    erased_pill_area = pill_out[1][by : by + bh, bx : bx + bw]
    # 原纯白底条占比极高，擦除后整区应恢复为绿色背景，不得残留纯白底条像素
    white_residual_ratio = float(np.mean(np.min(erased_pill_area, axis=-1) > 220))
    assert white_residual_ratio < 0.02
    assert float(np.mean(np.abs(erased_pill_area.astype(np.float32) - green_bg[by : by + bh, bx : bx + bw].astype(np.float32)))) < 12.0


@pytest.mark.usefixtures("video_client")
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_mix_bgm_audio_for_compliant_visual_inpaint_and_silent_source(app_dir, tmp_path):
    import json

    ctx = get_context()
    seed(ctx)
    root = ctx.paths.data_dir / "videos"

    # 1. 合标带原声视频 + mix_bgm（走视频流 copy + amix 混音）
    src_with_audio = tmp_path / "with_audio.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=1080x1080:r=25:d=1.6",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1.6",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-y", str(src_with_audio),
        ],
        check=True,
    )
    orig = engine.finalize_video_file(root, src_with_audio, "带原声.mp4")
    ctx.products.update_video_pool("video-test", asset=orig)

    mix_req = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig["id"],
            "audio_mode": "mix_bgm",
            "bgm_id": "builtin:warm_epiano",
        }).encode(),
    )
    assert handle_post(mix_req, mix_req.path)
    mix_res, s1 = _video_response(mix_req)
    assert s1 == 200
    mixed = next(item for item in mix_res["video_pool"] if item["id"] == mix_res["video_id"])
    assert mixed["filename"] == "带原声（混音-温暖电钢琴）.mp4"
    assert _audio_stream_count(video_service.video_path(root, mixed["id"])) == 1
    assert 1.3 <= mixed["duration"] <= 1.9

    # 2. 叠加无痕补齐 + 裁剪 + 字幕 + mix_bgm（验证两阶段 inpaint + amix + 字幕输入索引偏移正确）
    combo_req = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": orig["id"],
            "audio_mode": "mix_bgm",
            "bgm_id": "builtin:fresh_showcase",
            "crop": {"bottom": 0.1},
            "masks": [{"x": 0.1, "y": 0.1, "w": 0.25, "h": 0.12, "style": "inpaint"}],
            "subtitles": [{"text": "Супер цена", "x": 0.15, "y": 0.72, "w": 0.7, "h": 0.14, "bg_style": "outline", "erase_mode": "inpaint"}],
        }).encode(),
    )
    assert handle_post(combo_req, combo_req.path)
    combo_res, s2 = _video_response(combo_req)
    assert s2 == 200
    combo = next(item for item in combo_res["video_pool"] if item["id"] == combo_res["video_id"])
    assert combo["filename"] == "带原声（打码-裁剪-字幕-混音-轻快展示）.mp4"
    assert _audio_stream_count(video_service.video_path(root, combo["id"])) == 1
    assert 1.3 <= combo["duration"] <= 1.9

    # 3. 源视频本身无音轨 + mix_bgm：自动平滑退化为纯背景音乐而不报 amix 错误
    src_silent = tmp_path / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=gray:s=1080x1080:r=25:d=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", "-y", str(src_silent),
        ],
        check=True,
    )
    silent_asset = engine.finalize_video_file(root, src_silent, "无声原片.mp4")
    ctx.products.update_video_pool("video-test", asset=silent_asset)
    silent_mix = _DummyHandler(
        "/api/video-pool/reprocess",
        json.dumps({
            "product_id": "video-test",
            "video_id": silent_asset["id"],
            "audio_mode": "mix_bgm",
            "bgm_id": "builtin:calm_ambient",
        }).encode(),
    )
    assert handle_post(silent_mix, silent_mix.path)
    silent_res, s3 = _video_response(silent_mix)
    assert s3 == 200
    assert _audio_stream_count(video_service.video_path(root, silent_res["video_id"])) == 1








@pytest.mark.usefixtures("video_client")
@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 FFmpeg 工具")
def test_video_cut_removes_middle_frames_and_original_audio(app_dir, tmp_path):
    """删除绿色片段，核对切口前后帧、原声、成片时间轴打码以及原文件。"""
    import json
    import numpy as np
    from erp_web.schemas.requests import RequestValidationError

    ctx = get_context()
    seed(ctx)
    root = ctx.paths.data_dir / "videos"
    src = tmp_path / "cuts.mp4"
    inputs = []
    for color, freq in [("red", 440), ("green", 880), ("blue", 1320)]:
        inputs += ["-f", "lavfi", "-i", f"color=c={color}:s=1080x600:r=25:d=1",
                   "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration=1"]
    subprocess.run(["ffmpeg", "-v", "error", *inputs, "-filter_complex",
                    "[0:v][1:a][2:v][3:a][4:v][5:a]concat=n=3:v=1:a=1[v][a]",
                    "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-c:a", "aac", "-y", str(src)], check=True)
    asset = engine.finalize_video_file(root, src, "三色.mp4")
    ctx.products.update_video_pool("video-test", asset=asset)
    orig = video_service.video_path(root, asset["id"])
    before = orig.read_bytes()

    def submit(segments, **kwargs):
        body = {"product_id": "video-test", "video_id": asset["id"], "segments": segments, **kwargs}
        req = _DummyHandler("/api/video-pool/reprocess", json.dumps(body).encode())
        handle_post(req, req.path)
        result, status = _video_response(req)
        assert status == 200
        return video_service.video_path(root, result["video_id"])

    keep = [{"start_frame": 0, "end_frame": 25}, {"start_frame": 50, "end_frame": 75}]
    for invalid in ([], keep[::-1], [keep[0], keep[0]], [{"start_frame": 2, "end_frame": 2}],
                    [{"start_frame": 0, "end_frame": 76}], [{"start_frame": False, "end_frame": 5}]):
        with pytest.raises(RequestValidationError, match="片段"):
            submit(invalid)

    def pixels(path):
        image = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=16:10",
                                         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        return np.frombuffer(image, dtype=np.uint8).reshape(-1, 10, 16, 3)

    def sound(path):
        audio = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
                                         "-ar", "44100", "-f", "f32le", "-"])
        return np.frombuffer(audio, dtype=np.float32)

    joined = submit(keep)
    frames = pixels(joined)
    assert len(frames) == 50
    assert np.all(frames[:25, 2, 2, 0] > 235)
    assert np.all(frames[25:, 2, 2, 2] > 235)
    audio = sound(joined)
    assert abs(len(audio) - 88200) < 1024
    for second, frequency in enumerate([440, 1320]):
        start = second * 44100 + 4410
        spectrum = np.abs(np.fft.rfft(audio[start:start + 35280]))
        assert abs(np.argmax(spectrum) / 0.8 - frequency) < 2

    masked = submit(keep, audio_mode="mute", masks=[{"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5,
                    "style": "solid", "opacity": 1, "color": "#000000", "start_sec": 1, "end_sec": 1.4}])
    frames = pixels(masked)
    assert len(frames) == 50
    assert frames[24, 5, 8, 0] > 235 and frames[25:35, 5, 8].max() < 10 and frames[35, 5, 8, 2] > 235

    # 配乐在成片时间轴上连续播放，无痕处理先选帧后打码，不能再剪一次。
    mixed = engine.reprocess_pool_video(root, asset["id"], "混音.mp4", audio_mode="mix_bgm",
        bgm_path=orig, segments=keep, masks=[{"x": 0.1, "y": 0.1, "w": 0.15, "h": 0.1,
                                            "style": "inpaint", "start_sec": 1, "end_sec": 1.3}])
    path = video_service.video_path(root, mixed["id"])
    assert len(pixels(path)) == 50
    spectrum = np.abs(np.fft.rfft(sound(path)[48510:83790]))
    assert spectrum[704] > 100 and spectrum[1056] > 100
    tail = submit([keep[1]])
    assert len(pixels(tail)) == 25 and abs(len(sound(tail)) - 44100) < 1024
    assert orig.read_bytes() == before
