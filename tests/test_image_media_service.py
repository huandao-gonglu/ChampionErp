"""图片第一性原理优化契约测试：无透明 PNG 压缩、WebP 缩略图、S3 preview/ 同步与 /file 缓存。"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import io
from pathlib import Path
import threading
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image
import pytest

from erp_web.context import get_context
from erp_web.http_handler import Handler
from erp_web.http_route_units import static_routes
from erp_web.runtime_units.image_pool_core import _pool_display_item, current_image_pool
from erp_web.services import (
    desktop_asset_service,
    image_media_service,
    image_service,
    image_translate_service,
)
from erp_web.services.image_hosting_config import preview_storage_key, public_url, target_fingerprint
from erp_web.services.s3_image_storage import S3ImageStorage
from tests.image_hosting_test_utils import profile as make_s3_profile


def _encode_png(mode: str, size: tuple[int, int], color: tuple[int, ...], *, textured: bool = True) -> bytes:
    img = Image.new(mode, size, color)
    if textured:
        # 模拟自然摄影/AI 生图平滑色彩加轻微随机噪点，PNG 体积膨胀而 JPEG Q92 显著压缩。
        import random

        rng = random.Random(42)
        w, h = size
        channels = len(color)
        raw_pixels = bytearray(w * h * channels)
        idx = 0
        for y in range(h):
            gy = int((y / max(1, h - 1)) * 200)
            for x in range(w):
                gx = int((x / max(1, w - 1)) * 200)
                noise = rng.randint(0, 12)
                raw_pixels[idx] = min(255, gx + noise)
                if channels >= 2:
                    raw_pixels[idx + 1] = min(255, gy + noise)
                if channels >= 3:
                    raw_pixels[idx + 2] = min(255, ((gx + gy) // 2) + noise)
                if channels == 4:
                    raw_pixels[idx + 3] = color[3]
                idx += channels
        img = Image.frombytes(mode, size, bytes(raw_pixels))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_normalize_image_bytes_compresses_opaque_png_and_preserves_alpha() -> None:
    opaque_rgb = _encode_png("RGB", (640, 480), (120, 180, 60))
    opaque_rgba = _encode_png("RGBA", (640, 480), (120, 180, 60, 255))
    transparent_rgba = _encode_png("RGBA", (200, 200), (120, 180, 60, 128))
    tiny_solid = _encode_png("RGB", (4, 4), (255, 0, 0), textured=False)

    out_rgb, ext_rgb = image_media_service.normalize_image_bytes_for_storage(opaque_rgb, ".png")
    assert ext_rgb == ".jpg"
    assert len(out_rgb) < len(opaque_rgb)
    with Image.open(io.BytesIO(out_rgb)) as img:
        assert img.format == "JPEG"
        assert img.size == (640, 480)

    out_rgba, ext_rgba = image_media_service.normalize_image_bytes_for_storage(opaque_rgba, ".png")
    assert ext_rgba == ".jpg"
    assert len(out_rgba) < len(opaque_rgba)
    with Image.open(io.BytesIO(out_rgba)) as img:
        assert img.format == "JPEG"

    out_alpha, ext_alpha = image_media_service.normalize_image_bytes_for_storage(transparent_rgba, ".png")
    assert ext_alpha == ".png"
    assert out_alpha == transparent_rgba

    # 极小纯色 PNG 转 JPEG 反而更大，应自动保留原 PNG 不做负优化
    out_tiny, ext_tiny = image_media_service.normalize_image_bytes_for_storage(tiny_solid, ".png")
    assert ext_tiny == ".png"
    assert out_tiny == tiny_solid


def test_storage_entries_normalize_opaque_png_and_generate_local_webp_variants(app_dir: Path, tmp_path: Path) -> None:
    opaque_png = _encode_png("RGB", (1400, 1000), (200, 40, 40))
    b64_png = base64.b64encode(opaque_png).decode("ascii")

    # 1) upload_images
    uploaded = image_service.upload_images(
        app_dir,
        [{"filename": "banner.png", "data_url": f"data:image/png;base64,{b64_png}"}],
        "prod-opt",
    )[0]
    saved = app_dir / uploaded["path"]
    assert saved.suffix == ".jpg"
    assert uploaded["content_sha256"]
    images_dir = app_dir / "data" / "images"
    for variant, max_side in (("thumb", 320), ("preview", 960)):
        thumb = image_media_service.local_variant_path(images_dir, uploaded["content_sha256"], variant)
        assert thumb.is_file()
        with Image.open(thumb) as img:
            assert img.format == "WEBP"
            assert max(img.size) <= max_side

    # 2) store_chat_image
    chat_item = image_service.store_chat_image(app_dir, "prod-chat", opaque_png)
    assert Path(chat_item["path"]).suffix == ".jpg"
    assert image_media_service.local_variant_path(images_dir, chat_item["content_sha256"], "thumb").is_file()

    # 3) desktop_asset_service (复用 upload_images)
    collected = desktop_asset_service.save_collected_asset(
        app_dir,
        {"data": b64_png, "url": "https://img.example.test/raw.png"},
    )
    assert Path(collected["path"]).suffix == ".jpg"
    assert image_media_service.local_variant_path(images_dir, collected["content_sha256"], "preview").is_file()

    # 4) image_translate_service (translate & edit)
    translated = image_translate_service._store_translated_item(
        app_dir,
        {"bytes": opaque_png, "suffix": ".png"},
        "prod-ai",
        0,
        "ru",
        ["yandex"],
    )
    assert Path(translated["path"]).suffix == ".jpg"
    assert image_media_service.local_variant_path(images_dir, translated["content_sha256"], "thumb").is_file()

    edited = image_translate_service._store_edited_item(
        app_dir,
        {"bytes": opaque_png, "suffix": ".png"},
        "prod-ai",
        0,
        ["yandex"],
        "去文字",
    )
    assert Path(edited["path"]).suffix == ".jpg"
    assert image_media_service.local_variant_path(images_dir, edited["content_sha256"], "preview").is_file()


def test_concurrent_ensure_local_variant_deduplicates_encoding(app_dir: Path, monkeypatch) -> None:
    images_dir = app_dir / "data" / "images"
    src = images_dir / "legacy" / "big.jpg"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 900), (10, 90, 200)).save(src, format="JPEG", quality=92)

    encode_count = 0
    real_encode = image_media_service._encode_webp_variant

    def counted_encode(source_path: Path, max_side: int, quality: int) -> bytes:
        nonlocal encode_count
        encode_count += 1
        return real_encode(source_path, max_side, quality)

    monkeypatch.setattr(image_media_service, "_encode_webp_variant", counted_encode)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(
            lambda _: image_media_service.ensure_local_variant(src, "thumb", images_dir=images_dir),
            range(8),
        ))

    assert encode_count == 1
    paths = {item[0] for item in results}
    assert len(paths) == 1
    thumb_path = next(iter(paths))
    assert thumb_path.is_file()
    assert not list(thumb_path.parent.glob("*.tmp"))


def test_preview_storage_key_and_s3_deliver_preview(monkeypatch) -> None:
    s3_profile = make_s3_profile(key_prefix="erp-prod")
    digest = "a" * 64
    key = preview_storage_key(s3_profile, digest, "thumb")
    assert key == f"erp-prod/preview/aa/{digest}_thumb.webp"
    assert preview_storage_key(make_s3_profile(key_prefix=""), digest, "preview") == f"preview/aa/{digest}_preview.webp"
    with pytest.raises(Exception):
        preview_storage_key(s3_profile, digest, "original")

    buf = io.BytesIO()
    Image.new("RGB", (120, 120), (30, 120, 200)).save(buf, format="WEBP", quality=82)
    webp_bytes = buf.getvalue()

    storage = S3ImageStorage(s3_profile)
    puts: list[dict] = []
    head_hits = {"exists": False}

    def fake_preview_exists(key_arg: str, payload_digest: str, length: int) -> bool:
        assert key_arg == key
        assert length == len(webp_bytes)
        return head_hits["exists"]

    def fake_put_image(key_arg: str, data: bytes, payload_digest: str, content_type: str, *, cache_control: str, extra_metadata=None) -> None:
        puts.append({
            "key": key_arg,
            "content_type": content_type,
            "cache_control": cache_control,
            "extra_metadata": extra_metadata,
            "length": len(data),
        })
        head_hits["exists"] = True

    monkeypatch.setattr(storage, "_preview_exists", fake_preview_exists)
    monkeypatch.setattr(storage, "_put_image", fake_put_image)

    first_url = storage.deliver_preview(webp_bytes, digest=digest, variant="thumb")
    second_url = storage.deliver_preview(webp_bytes, digest=digest, variant="thumb")
    assert first_url == second_url == public_url(s3_profile, key)
    assert len(puts) == 1
    assert puts[0]["content_type"] == "image/webp"
    assert puts[0]["cache_control"] == "public, max-age=31536000, immutable"
    assert puts[0]["extra_metadata"] == {"source_sha256": digest}


def test_display_projection_uses_cdn_when_synced_and_resets_on_s3_target_change(app_dir: Path, monkeypatch) -> None:
    images_dir = app_dir / "data" / "images"
    src = images_dir / "demo" / "item.jpg"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1000, 1000), (90, 90, 90)).save(src, format="JPEG", quality=90)
    digest = image_media_service.file_content_sha256(src)

    scheduled: list[tuple[str, str]] = []
    monkeypatch.setattr(
        image_media_service,
        "schedule_preview_sync",
        lambda source_path, variant, **kw: scheduled.append((variant, target_fingerprint(kw["profile"]))) or True,
    )

    profile_a = make_s3_profile(public_base_url="https://cdn-a.example.test", key_prefix="shop")
    profile_b = make_s3_profile(public_base_url="https://cdn-b.example.test", key_prefix="shop")

    # 1) 未同步：返回本地 /file 兜底地址并触发后台异步同步
    before = _pool_display_item({"id": "img-1", "path": str(src), "status": "ready"}, app_dir, s3_profile=profile_a)
    assert f"variant=thumb&v={digest[:12]}" in before["thumb_url"]
    assert f"variant=preview&v={digest[:12]}" in before["preview_url"]
    assert f"&v={digest[:12]}" in before["original_url"]
    assert "variant=" not in before["original_url"]
    assert before["fallback_thumb_url"] == before["thumb_url"]
    assert before["fallback_preview_url"] == before["preview_url"]
    assert {item[0] for item in scheduled} == {"thumb", "preview"}

    # 2) 标记同步完成后：立即切到 CDN preview/，fallback 始终留在本地 /file
    image_media_service.mark_preview_synced(images_dir, profile_a, digest, "thumb")
    image_media_service.mark_preview_synced(images_dir, profile_a, digest, "preview")
    synced = _pool_display_item({"id": "img-1", "path": str(src), "status": "ready"}, app_dir, s3_profile=profile_a)
    assert synced["thumb_url"] == f"https://cdn-a.example.test/shop/preview/{digest[:2]}/{digest}_thumb.webp"
    assert synced["preview_url"] == f"https://cdn-a.example.test/shop/preview/{digest[:2]}/{digest}_preview.webp"
    assert synced["fallback_thumb_url"].startswith("/file?path=")
    assert synced["fallback_preview_url"].startswith("/file?path=")
    assert synced["original_url"].startswith("/file?path=")

    # 3) 管理员切换 S3 目标后，target_fingerprint 变化自动失效，零迁移回退本地并重新调度回填
    scheduled.clear()
    switched = _pool_display_item({"id": "img-1", "path": str(src), "status": "ready"}, app_dir, s3_profile=profile_b)
    assert switched["thumb_url"].startswith("/file?path=")
    assert switched["preview_url"].startswith("/file?path=")
    assert {item[0] for item in scheduled} == {"thumb", "preview"}


def test_list_projections_output_thumb_and_fallback(app_dir: Path) -> None:
    ctx = get_context()
    src = app_dir / "data" / "images" / "list" / "main.jpg"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (800, 800), (150, 80, 40)).save(src, format="JPEG", quality=90)
    digest = image_media_service.file_content_sha256(src)

    rows = ctx.products.sanitize_products_index([{"product_id": "p1", "main_image": str(src)}])
    assert len(rows) == 1
    assert f"variant=thumb&v={digest[:12]}" in rows[0]["main_image"]
    assert rows[0]["main_image_fallback"] == rows[0]["main_image"]
    assert f"&v={digest[:12]}" in rows[0]["main_image_original"]
    assert "variant=" not in rows[0]["main_image_original"]


def test_file_route_serves_webp_variants_etag_304_and_private_cache(app_dir: Path) -> None:
    ctx = get_context()
    images_dir = ctx.paths.images_dir
    src = images_dir / "http-test" / "photo.jpg"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 900), (60, 130, 190)).save(src, format="JPEG", quality=92)
    digest = image_media_service.file_content_sha256(src)

    debug_img = ctx.paths.collect_debug_dir / "snap.png"
    debug_img.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 400), (10, 10, 10)).save(debug_img, format="PNG")

    class _TestFileHandler(Handler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/file":
                static_routes.serve_file(self, parsed, (images_dir, ctx.paths.collect_debug_dir))
                return
            self.send_json({"ok": True})

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestFileHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        # 1) variant=thumb + v=<sha12> -> WebP + private immutable + ETag
        thumb_url = f"{base}/file?path={urllib.parse.quote(str(src), safe='')}&variant=thumb&v={digest[:12]}"
        with urllib.request.urlopen(thumb_url) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/webp"
            assert resp.headers["Cache-Control"] == "private, max-age=31536000, immutable"
            etag = resp.headers["ETag"]
            assert etag
            body = resp.read()
        with Image.open(io.BytesIO(body)) as img:
            assert img.format == "WEBP"
            assert max(img.size) <= 320

        # 2) If-None-Match -> 304 Not Modified
        req_304 = urllib.request.Request(thumb_url, headers={"If-None-Match": etag})
        with pytest.raises(urllib.error.HTTPError) as err_304:
            urllib.request.urlopen(req_304)
        assert err_304.value.code == 304
        assert err_304.value.headers["ETag"] == etag
        assert err_304.value.headers["Cache-Control"] == "private, max-age=31536000, immutable"

        # 3) 不带 v= -> private, max-age=86400
        orig_url = f"{base}/file?path={urllib.parse.quote(str(src), safe='')}"
        with urllib.request.urlopen(orig_url) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/jpeg"
            assert resp.headers["Cache-Control"] == "private, max-age=86400"

        # 4) 非法 variant 与直接探测 .thumbs 目录一律 404
        bad_variant = f"{base}/file?path={urllib.parse.quote(str(src), safe='')}&variant=hacked"
        with pytest.raises(urllib.error.HTTPError) as err_bad:
            urllib.request.urlopen(bad_variant)
        assert err_bad.value.code == 404

        thumb_file = image_media_service.local_variant_path(images_dir, digest, "thumb")
        direct_thumb = f"{base}/file?path={urllib.parse.quote(str(thumb_file), safe='')}"
        with pytest.raises(urllib.error.HTTPError) as err_hidden:
            urllib.request.urlopen(direct_thumb)
        assert err_hidden.value.code == 404

        # 5) 采集调试截图不走缩略图转换
        debug_url = f"{base}/file?path={urllib.parse.quote(str(debug_img), safe='')}&variant=thumb"
        with urllib.request.urlopen(debug_url) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "image/png"

        # 6) 普通 API 路由仍严格保持 no-store
        with urllib.request.urlopen(f"{base}/api/ping") as resp:
            assert resp.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()
        server.server_close()


def test_nginx_configs_enable_buffering_and_private_cache_passthrough_for_file() -> None:
    root = Path(__file__).resolve().parents[1]
    cf_conf = (root / "deploy/nginx/champion-cloudflare.conf").read_text(encoding="utf-8")
    ip_conf = (root / "deploy/nginx/champion-public-ip.conf").read_text(encoding="utf-8")

    assert "location = /file {" in cf_conf
    assert "proxy_buffering on;" in cf_conf
    assert "location = /file {" in ip_conf
    assert "proxy_buffering on;" in ip_conf
    # server 级不能再提前 proxy_hide_header Cache-Control，避免拦截 location = /file 的 private 缓存头
    file_block_pos = cf_conf.index("location = /file {")
    server_443_pos = cf_conf.index("listen 443 ssl http2;")
    between = cf_conf[server_443_pos:file_block_pos]
    assert "proxy_hide_header Cache-Control;" not in between
