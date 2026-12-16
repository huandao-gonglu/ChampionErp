from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from erp_web.services import image_media_service
from erp_web.services.image_hosting_config import PREVIEW_VARIANTS

_VERSION_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{8,64}$")


FRONTEND_CONTENT_TYPES = {
    ".wasm": "application/wasm",
    ".tar": "application/octet-stream",
    ".txt": "text/plain; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}

FILE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def send_raw(
    handler: Any,
    raw: bytes,
    content_type: str,
    status: int = 200,
    *,
    extra_headers: dict[str, str] | None = None,
) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(raw)))
    for keyword, value in (extra_headers or {}).items():
        handler.send_header(keyword, value)
    handler.end_headers()
    handler.wfile.write(raw)


def _etag_matches(if_none_match: str, etag: str) -> bool:
    raw = str(if_none_match or "").strip()
    if not raw:
        return False
    if raw == "*":
        return True
    normalized_target = etag.removeprefix("W/").strip()
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        if candidate == "*" or candidate.removeprefix("W/").strip() == normalized_target:
            return True
    return False


def serve_frontend_asset(
    handler: Any,
    parsed: urllib.parse.ParseResult,
    front_dist_dir: Path,
) -> None:
    rel_path = urllib.parse.unquote(parsed.path.lstrip("/"))
    try:
        path = (front_dist_dir / rel_path).resolve()
        root = front_dist_dir.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise FileNotFoundError
        # Vite 以内容指纹发布识别模型和运行时，跨页面复用大文件。
        versioned = re.fullmatch(r"assets/(?:PP-OCRv6_tiny_|ort-wasm-|worker-entry-)[\w.-]+-[\w-]{8}\.(?:tar|wasm|js)", rel_path)
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if versioned else None
        send_raw(handler, path.read_bytes(), FRONTEND_CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"),
                 extra_headers=headers)
    except Exception:
        handler.send_response(404)
        handler.end_headers()


def serve_file(
    handler: Any,
    parsed: urllib.parse.ParseResult,
    media_roots: Iterable[Path],
    *, video_root: Path | None = None,
    bgm_root: Path | None = None,
    shared_bgm_root: Path | None = None,
) -> None:
    params = urllib.parse.parse_qs(parsed.query)
    raw_path = urllib.parse.unquote(params.get("path", [""])[0])
    variant = str(params.get("variant", [""])[0] or "").strip().lower()
    version = str(params.get("v", [""])[0] or "").strip().lower()
    if variant and variant not in PREVIEW_VARIANTS:
        handler.send_response(404)
        handler.end_headers()
        return
    try:
        images_root = matched_root = None
        if "video" in params and video_root is not None:
            from erp_web.services.video_service import video_path
            poster = params.get("poster") == ["1"]
            path = video_path(video_root, params["video"][0], poster=poster).resolve()
            if variant or not path.is_relative_to(video_root.resolve()) or not path.is_file():
                raise FileNotFoundError
            target_path = path
            content_type = "image/jpeg" if poster else "video/mp4"
        elif "bgm" in params and bgm_root is not None:
            from erp_web.services.video_bgm_service import resolve_bgm_path
            if variant:
                raise FileNotFoundError
            target_path, _ = resolve_bgm_path(bgm_root, params["bgm"][0], shared_root=shared_bgm_root)
            content_type = "audio/mpeg"
        else:
            path = Path(raw_path).resolve()
            roots = [root.resolve() for root in media_roots]
            matched_root = next((root for root in roots if path.is_relative_to(root)), None)
            if (
                path.suffix.lower() not in FILE_CONTENT_TYPES
                or matched_root is None
                or image_media_service.THUMBS_DIR_NAME in path.relative_to(matched_root).parts
                or not path.is_file()
            ):
                raise FileNotFoundError

            images_root = roots[0] if roots else None
            target_path = path
            content_type = FILE_CONTENT_TYPES[path.suffix.lower()]
        etag_prefix = "orig"
        if variant and images_root is not None and matched_root == images_root:
            try:
                thumb_path, digest = image_media_service.ensure_local_variant(
                    path, variant, images_dir=images_root,
                )
                target_path = thumb_path
                content_type = "image/webp"
                etag_prefix = variant
                image_media_service.schedule_preview_sync(
                    path, variant, images_dir=images_root, digest=digest,
                )
            except Exception:
                # 损坏或异常原图生成缩略图失败时安全回退原图。
                target_path = path
                content_type = FILE_CONTENT_TYPES[path.suffix.lower()]
                etag_prefix = "orig"

        stat = target_path.stat()
        etag = f'"{etag_prefix}-{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        has_version = bool(_VERSION_FINGERPRINT_PATTERN.fullmatch(version))
        cache_control = (
            "private, max-age=31536000, immutable"
            if has_version
            else "private, max-age=86400"
        )
        headers = getattr(handler, "headers", None)
        if_none_match = headers.get("If-None-Match", "") if headers is not None and hasattr(headers, "get") else ""
        if _etag_matches(if_none_match, etag):
            handler.send_response(304)
            handler.send_header("ETag", etag)
            handler.send_header("Cache-Control", cache_control)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return

        extra_headers = {"ETag": etag, "Cache-Control": cache_control}
        if hasattr(handler, "send_file_stream"):
            handler.send_file_stream(
                target_path,
                content_type=content_type,
                extra_headers=extra_headers,
            )
        else:
            send_raw(handler, target_path.read_bytes(), content_type, extra_headers=extra_headers)
    except Exception:
        handler.send_response(404)
        handler.end_headers()


def serve_ml_auth_page(handler: Any) -> None:
    raw = (
        "<html><body style=\"font-family:Arial;padding:24px\">"
        "<h2>Mercado Libre 授权说明</h2>"
        "<p>ERP 默认使用 https://example.com/callback 作为 Redirect URI，与现有本地软件保持一致。</p>"
        "<p>点击“生成授权链接”后，用当前登录店铺的浏览器打开链接；授权完成后即使 example.com 页面打不开也没关系，请复制地址栏中包含 code= 的完整回调地址。</p>"
        "<p>Access Token 和 Refresh Token 会由 ERP 用 code 自动换取并保存在本机私有配置中。</p>"
        "</body></html>"
    ).encode("utf-8")
    send_raw(handler, raw, "text/html; charset=utf-8")


def serve_store_help_page(handler: Any, platform: str) -> None:
    title = "Ozon 授权说明"
    body = (
        "<p>Ozon 当前使用 Seller API 的 Client ID 和 API Key。</p>"
        "<p>请在 Ozon Seller 后台的 API 设置中创建或查看 API Key，然后填入 ERP。</p>"
        "<p>保存后点击“测试授权”，ERP 会尝试读取店铺或仓库信息来验证授权。</p>"
    )
    raw = f"<html><body style=\"font-family:Arial;padding:24px\"><h2>{title}</h2>{body}</body></html>".encode("utf-8")
    send_raw(handler, raw, "text/html; charset=utf-8")


def handle_ml_callback(
    handler: Any,
    parsed: urllib.parse.ParseResult,
    *,
    exchange_code: Callable[[dict[str, Any]], dict[str, Any]],
    mask_secret: Callable[[Any], str],
) -> None:
    params = urllib.parse.parse_qs(parsed.query)
    code = params.get("code", [""])[0] or ""
    masked_code = mask_secret(code)
    status = "received"
    message = "授权 code 已接收。"
    try:
        if code:
            # OAuth 客户端凭据与 PKCE verifier 只从后端 store_auth 读取，
            # 绝不接受 URL 参数，避免进入浏览器历史、代理日志和 Referer。
            exchange_code({"code_or_url": code, "state": params.get("state", [""])[0]})
            status = "exchanged"
            message = "授权 code 已接收，并已尝试自动换取 token。"
        else:
            status = "missing_code"
            message = "没有在回跳 URL 中找到 code 参数。"
    except Exception as exc:
        status = "manual_required"
        message = f"ERP 已收到 code，但自动换 token 未完成：{exc}"

    safe_code = html.escape(code)
    safe_masked_code = html.escape(masked_code or "未收到")
    safe_message = html.escape(message)
    erp_url = "/auth"
    raw = f"""
<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>Mercado Libre 授权 code 已收到</title>
  <style>
    body {{ font-family: Arial, sans-serif; background: #f5f7fa; color: #1f2937; padding: 32px; }}
    .card {{ max-width: 760px; margin: 0 auto; background: white; border-radius: 14px; padding: 28px; box-shadow: 0 12px 28px rgba(15,23,42,.08); }}
    .badge {{ display: inline-block; background: #dbeafe; color: #1d4ed8; border-radius: 999px; padding: 6px 10px; font-size: 12px; font-weight: 700; }}
    .code {{ margin-top: 12px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; font-family: Consolas, monospace; }}
    button, a.button {{ display: inline-block; border: 0; border-radius: 10px; padding: 10px 14px; margin-right: 8px; background: #1d4ed8; color: white; text-decoration: none; cursor: pointer; }}
    .secondary {{ background: #e2e8f0; color: #0f172a; }}
    .note {{ color: #64748b; font-size: 14px; line-height: 1.6; }}
  </style>
</head>
<body>
  <div class="card">
    <span class="badge">{html.escape(status)}</span>
    <h1>Mercado Libre 授权 code 已收到</h1>
    <p>{safe_message}</p>
    <p class="note">如果 ERP 没有自动换 token，请复制下面的 code 回 ERP 授权页手动粘贴。code 是一次性的，有效时间短，使用后会失效。</p>
    <div class="code">脱敏显示：{safe_masked_code}</div>
    <textarea id="mlCode" style="position:absolute;left:-9999px">{safe_code}</textarea>
    <div style="margin-top:18px">
      <button onclick="navigator.clipboard && navigator.clipboard.writeText(document.getElementById('mlCode').value)">复制 code</button>
      <a class="button secondary" href="{erp_url}">返回 ERP 授权页</a>
    </div>
  </div>
</body>
</html>
""".encode("utf-8")
    send_raw(handler, raw, "text/html; charset=utf-8")
