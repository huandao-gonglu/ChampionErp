"""Image translation/conversion helpers for marketplace product images.

The real image provider is intentionally injectable so tests can exercise the
whole workflow without network calls. In production this module currently acts
as a safe local materializer: it validates image-AI configuration, accepts image
bytes returned by a provider callback, stores them under ``data/images``, and
returns normalized image-pool items.
"""

from __future__ import annotations

import base64
import binascii
import mimetypes
import os
from threading import Event, Lock
import time
import urllib.request

from erp_shared.browser_ai import canvas_model_supports_thinking_level, normalize_canvas_max_concurrency
from erp_shared.image_trace import enrich_image_trace, normalize_image_aspect_ratio
from erp_web.services.external_request_manager import managed_urlopen
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from . import ai_gateway, ai_model_config, ai_prompt_templates, gemini_canvas_runtime, image_input_optimizer, image_media_service, image_service
from .ai_run_cancellation import check_cancellation
from .desktop_connection_service import current_desktop_connection, delegate_connection_id

Provider = Callable[[dict[str, Any], dict[str, Any]], list[dict[str, Any]]]

SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
DEFAULT_TARGET_LANGUAGE = "es"
DEFAULT_IMAGE_SIZE = "1024x1024"
MAX_PROVIDER_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_AI_TIMEOUT_SECONDS = int(os.environ.get("AI_IMAGE_REQUEST_TIMEOUT_SECONDS", "180"))
BATCH_CONNECTION_CACHE_TTL_SECONDS = 30.0
MAX_BATCH_IMAGE_WORKERS = 8

_connection_check_lock = Lock()
_connection_check_cache: dict[tuple[Any, ...], tuple[float, int]] = {}
_connection_check_inflight: dict[tuple[Any, ...], tuple[Event, dict[str, Any]]] = {}


def clear_batch_connection_cache() -> None:
    """清空后端 Canvas 预检缓存（Google 账号变更或登出时调用）。"""
    with _connection_check_lock:
        _connection_check_cache.clear()


def batch_slot_scope(app_dir: Path, config: dict) -> str:
    """按实际生效的图片通道（桌面 Canvas 连接或 API 模型）生成并发配额池标识。"""
    try:
        model = ai_gateway.resolve_model_for_use_case(app_dir, config, "image.translate")
    except Exception:
        return ""
    if gemini_canvas_runtime.is_canvas_model(model):
        conn_id = current_desktop_connection()
        if not conn_id:
            try:
                conn_id = delegate_connection_id() or ""
            except Exception:
                conn_id = ""
        return f"desktop:{conn_id}" if conn_id else f"canvas:{Path(app_dir)}"
    model_id = str(model.get("id") or model.get("model") or "api").strip() or "api"
    return f"api:{Path(app_dir)}:{model_id}"


def service_status() -> dict[str, str]:
    return {"service": "image_translate", "status": "ready"}


def check_batch_connection(app_dir: Path, config: dict) -> int:
    """预检后返回可并行发送的图片数；Canvas 同模型并发预检单飞合并并短时缓存，避免多草稿同时涌入打爆桌面队列。"""
    model = ai_gateway.resolve_model_for_use_case(app_dir, config, "image.translate")
    if not gemini_canvas_runtime.is_canvas_model(model):
        return 3

    conn_id = current_desktop_connection() or delegate_connection_id() or ""
    try:
        configured_cap = normalize_canvas_max_concurrency(model.get("max_concurrency"))
    except ValueError:
        configured_cap = None
    effective_cap = (
        max(1, min(MAX_BATCH_IMAGE_WORKERS, configured_cap))
        if configured_cap is not None
        else MAX_BATCH_IMAGE_WORKERS
    )
    cache_key = (
        str(Path(app_dir)),
        conn_id,
        str(model.get("id") or ""),
        str(model.get("canvas_url") or model.get("browser_url") or ""),
        str(model.get("browser_profile") or ""),
        configured_cap,
        id(gemini_canvas_runtime.check_canvas_connection),
    )

    while True:
        check_cancellation()
        with _connection_check_lock:
            now = time.monotonic()
            cached = _connection_check_cache.get(cache_key)
            if cached is not None and cached[0] > now:
                return cached[1]
            inflight = _connection_check_inflight.get(cache_key)
            if inflight is None:
                done_event = Event()
                holder: dict[str, Any] = {}
                _connection_check_inflight[cache_key] = (done_event, holder)
                leader = True
            else:
                done_event, holder = inflight
                leader = False

        if not leader:
            while not done_event.wait(timeout=0.25):
                check_cancellation()
            if "error" in holder:
                raise holder["error"]
            if "ready" in holder:
                return int(holder["ready"])
            continue

        try:
            checked = gemini_canvas_runtime.check_canvas_connection(app_dir, model)
            if isinstance(checked, dict) and checked.get("max_concurrency") is not None:
                raw_workers = int(checked.get("max_concurrency") or 1)
            else:
                raw_workers = int((checked or {}).get("ready_accounts") or 1) if isinstance(checked, dict) else 1
            workers = max(1, min(effective_cap, raw_workers))
            with _connection_check_lock:
                _connection_check_cache[cache_key] = (time.monotonic() + BATCH_CONNECTION_CACHE_TTL_SECONDS, workers)
            holder["ready"] = workers
            return workers
        except BaseException as exc:
            holder["error"] = exc
            raise
        finally:
            with _connection_check_lock:
                if _connection_check_inflight.get(cache_key) == (done_event, holder):
                    _connection_check_inflight.pop(cache_key, None)
            done_event.set()


def build_translate_prompt(
    product: dict[str, Any],
    target_language: str = DEFAULT_TARGET_LANGUAGE,
    mode: str = "translate",
    app_dir: Path | str = ".",
    app_config: dict[str, Any] | None = None,
) -> str:
    """Build the prompt used to ask an image model to localize product images."""
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    title = str(product.get("name") or source.get("title") or "").strip()
    target = str(target_language or DEFAULT_TARGET_LANGUAGE).strip() or DEFAULT_TARGET_LANGUAGE
    mode_label = "translate existing text" if str(mode or "").strip().lower() == "translate" else "localized ecommerce conversion"
    template = ai_prompt_templates.load_ai_use_case_prompt_pair("image.translate")["user"]
    return ai_prompt_templates.render_prompt_template(
        template,
        {
            "mode": mode,
            "mode_label": mode_label,
            "target_language": target,
            "product_title": title,
        },
    )


def build_image_edit_prompt(user_prompt: str) -> str:
    """Return the exact user prompt for image-to-image editing."""

    return str(user_prompt or "").strip()


def select_source_images(
    product: dict[str, Any],
    image_ids: list[str] | None = None,
    platform: str = "",
) -> list[dict[str, Any]]:
    """Pick source image-pool items to send to an image conversion provider."""
    source = product.get("source") if isinstance(product.get("source"), dict) else {}
    pool = source.get("image_pool") if isinstance(source.get("image_pool"), list) else []
    items = image_service.normalize_pool(pool)
    ordered_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in image_ids or []:
        cleaned = str(raw_id).strip()
        if cleaned and cleaned not in seen_ids:
            seen_ids.add(cleaned)
            ordered_ids.append(cleaned)
    if ordered_ids:
        # 显式选择严格按调用方传入顺序返回，确保多参考图提示词中的“参考图 1/2”与实际顺序一致。
        by_id = {str(item.get("id") or ""): item for item in items}
        return [by_id[asset_id] for asset_id in ordered_ids if asset_id in by_id]
    platform_key = str(platform or "").strip().lower()
    if platform_key:
        platform_items = [
            item
            for item in items
            if platform_key in [str(value).strip().lower() for value in (item.get("platforms") or [])]
        ]
        if platform_items:
            items = platform_items
    selected_items = [item for item in items if item.get("selected")]
    return selected_items or items


def _bytes_from_result(result: dict[str, Any]) -> tuple[bytes, str]:
    raw = result.get("bytes")
    if isinstance(raw, bytes):
        suffix = str(result.get("suffix") or result.get("ext") or "").strip().lower()
        return raw, suffix or ".png"

    data_url = str(result.get("data_url") or result.get("dataUrl") or "").strip()
    if data_url:
        raw_bytes, suffix = image_service.decode_upload({"data_url": data_url})
        return raw_bytes, suffix

    b64 = str(result.get("b64_json") or result.get("base64") or "").strip()
    if b64:
        try:
            return base64.b64decode(b64), str(result.get("suffix") or ".png")
        except (binascii.Error, ValueError):
            return b"", ".png"

    path = str(result.get("path") or result.get("local_path") or "").strip()
    if path:
        from .workspace_files import owned_path
        candidate = owned_path(path)
        if candidate.exists() and candidate.is_file():
            return candidate.read_bytes(), candidate.suffix or ".png"

    url = str(result.get("url") or "").strip()
    if url.startswith(("http://", "https://")):
        request = urllib.request.Request(url, headers={"User-Agent": "champion-erp-image-ai/1.0"})
        try:
            with managed_urlopen(request, timeout=IMAGE_AI_TIMEOUT_SECONDS, source=__name__) as response:
                content_type = str(response.headers.get("Content-Type") or "")
                raw = response.read(MAX_PROVIDER_IMAGE_BYTES + 1)
            if len(raw) <= MAX_PROVIDER_IMAGE_BYTES:
                suffix = result.get("suffix") or result.get("ext") or ""
                return raw, _safe_suffix(str(suffix), content_type)
        except Exception:
            return b"", ".png"
    return b"", ".png"


def _local_source_path(app_dir: Path | str, item: dict[str, Any]) -> Path | None:
    for key in ("path", "local_path"):
        candidate = image_service.resolve_local_path(str(item.get(key) or ""), app_dir)
        if candidate and candidate.exists() and candidate.is_file():
            return candidate
    return None


def _safe_suffix(suffix: str, mime: str = "") -> str:
    text = str(suffix or "").strip().lower()
    if text and not text.startswith("."):
        text = f".{text}"
    if text == ".jpe":
        text = ".jpg"
    if text not in SUPPORTED_SUFFIXES and mime:
        text = mimetypes.guess_extension(mime.split(";", 1)[0].strip().lower()) or ".png"
    if text == ".jpe":
        text = ".jpg"
    return text if text in SUPPORTED_SUFFIXES else ".png"


def _trace_channel(cfg: dict[str, Any] | None) -> str:
    if not isinstance(cfg, dict) or not cfg:
        return ""
    if gemini_canvas_runtime.is_canvas_model(cfg):
        return "gemini_canvas"
    conn = ai_model_config.model_connection_type(cfg)
    if conn == ai_model_config.CONNECTION_TYPE_API:
        style = str(cfg.get("api_style") or "").strip()
        return f"api:{style}" if style else "api"
    if conn == ai_model_config.CONNECTION_TYPE_BROWSER:
        provider = str(cfg.get("browser_provider") or "").strip()
        return f"browser:{provider}" if provider else "browser"
    return conn


def _build_item_trace(
    app_dir: Path | str,
    result: dict[str, Any],
    *,
    raw_bytes: bytes,
    width: int,
    height: int,
    suffix: str,
    default_mode: str,
    cfg: dict[str, Any] | None = None,
    source_item: dict[str, Any] | None = None,
    source_items: list[dict[str, Any]] | None = None,
    aspect_ratio: str = "",
    combine_references: bool | None = None,
    reframed_to_square: bool | None = None,
) -> dict[str, Any]:
    ref_items = [source_item] if source_item is not None else list(source_items or [])
    source_paths = [path for item in ref_items if (path := _local_source_path(app_dir, item))]
    model_cfg = cfg if isinstance(cfg, dict) else {}
    mime = str(result.get("mime") or result.get("content_type") or "").split(";", 1)[0].strip()
    if not mime:
        mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".png": "image/png"}.get(suffix, "")
    raw_thinking = str(model_cfg.get("thinking_level") or "").strip()
    effective_thinking = (
        raw_thinking
        if raw_thinking and gemini_canvas_runtime.is_canvas_model(model_cfg) and canvas_model_supports_thinking_level(model_cfg.get("model"))
        else ""
    )
    return enrich_image_trace(
        result.get("trace"),
        channel=_trace_channel(model_cfg),
        provider=str(result.get("provider") or model_cfg.get("provider") or model_cfg.get("name") or "").strip(),
        requested_model=str(model_cfg.get("model") or "").strip(),
        mode=str(result.get("mode") or default_mode).strip(),
        aspect_ratio=aspect_ratio,
        size=str(model_cfg.get("size") or "").strip(),
        quality=str(model_cfg.get("quality") or "").strip(),
        thinking_level=effective_thinking,
        combine_references=combine_references,
        reframed_to_square=reframed_to_square,
        source_paths=source_paths,
        result_bytes=raw_bytes,
        result_width=width,
        result_height=height,
        result_mime=mime,
    )


def _store_translated_item(
    app_dir: Path | str,
    result: dict[str, Any],
    product_id: str,
    index: int,
    target_language: str,
    platform_values: list[str],
    source_item: dict[str, Any] | None = None,
    *,
    cfg: dict[str, Any] | None = None,
    source_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw, suffix = _bytes_from_result(result)
    if not raw:
        raise RuntimeError("图片翻译结果为空，未收到图片数据")
    suffix = _safe_suffix(suffix, str(result.get("mime") or result.get("content_type") or ""))
    original_raw = raw
    raw, suffix = image_media_service.normalize_image_bytes_for_storage(raw, suffix)
    target_dir = image_service.images_root(app_dir) / image_service.safe_segment(product_id, "translated") / "translated"
    target_dir.mkdir(parents=True, exist_ok=True)
    source_id = str((source_item or {}).get("id") or result.get("source_id") or index + 1).strip()
    # 每次处理都是独立版本，不能因原图或供应商文件名相同覆盖历史文件。
    filename = f"translated_{uuid4().hex}{suffix}"
    dest = target_dir / filename
    dest.write_bytes(raw)
    digest = image_media_service.prepare_stored_image(app_dir, dest)
    width, height = image_service.image_dimensions(dest)
    rel_path = image_service.relative_to_app(dest, app_dir)
    trace = _build_item_trace(
        app_dir,
        result,
        raw_bytes=original_raw,
        width=width,
        height=height,
        suffix=suffix,
        default_mode="translate",
        cfg=cfg,
        source_item=source_item,
        source_items=source_items,
    )
    translate_meta: dict[str, Any] = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": result.get("mode", "translate"),
    }
    if trace:
        translate_meta["trace"] = trace
    item = image_service.normalize_item(
        {
            "id": dest.stem,
            "path": rel_path,
            "local_path": rel_path,
            "preview_url": image_service.file_url(dest),
            "content_sha256": digest,
            "origin": "ai_translated",
            "usage": str((source_item or {}).get("usage") or result.get("usage") or ("main" if index == 0 else "detail")),
            "platforms": result.get("platforms") or platform_values,
            "is_main": bool(result.get("is_main", index == 0)),
            "selected": bool(result.get("selected", True)),
            "width": width,
            "height": height,
            "status": "ready",
            "note": f"AI image translation to {target_language}",
            "derived_from_id": source_id,
            "target_language": target_language,
            "provider": result.get("provider", ""),
            "raw": {"image_translate": translate_meta},
        },
        index,
        app_dir,
    )
    item["derived_from_id"] = source_id
    item["target_language"] = target_language
    item["provider"] = str(result.get("provider") or "").strip()
    return item


def _store_edited_item(
    app_dir: Path | str,
    result: dict[str, Any],
    product_id: str,
    index: int,
    platform_values: list[str],
    prompt: str,
    source_item: dict[str, Any] | None = None,
    *,
    cfg: dict[str, Any] | None = None,
    source_items: list[dict[str, Any]] | None = None,
    aspect_ratio: str = "",
    combine_references: bool | None = None,
    reframe_to_square: bool = False,
) -> dict[str, Any]:
    raw, suffix = _bytes_from_result(result)
    if not raw:
        raise RuntimeError("图片编辑结果为空，未收到图片数据")
    raw_mime = str(result.get("mime") or result.get("content_type") or "")
    suffix = _safe_suffix(suffix, raw_mime)
    reframed = False
    if reframe_to_square:
        effective_mime = raw_mime.split(";", 1)[0].strip() or {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".png": "image/png",
        }.get(suffix, "image/jpeg")
        raw, _, _, reframed = image_input_optimizer.expand_clean_studio_image_to_square(
            raw, mime=effective_mime,
        )
    original_raw = raw
    raw, suffix = image_media_service.normalize_image_bytes_for_storage(raw, suffix)
    target_dir = image_service.images_root(app_dir) / image_service.safe_segment(product_id, "edited") / "edited"
    target_dir.mkdir(parents=True, exist_ok=True)
    source_id = str((source_item or {}).get("id") or result.get("source_id") or index + 1).strip()
    filename = f"edited_{uuid4().hex}{suffix}"
    dest = target_dir / filename
    dest.write_bytes(raw)
    digest = image_media_service.prepare_stored_image(app_dir, dest)
    width, height = image_service.image_dimensions(dest)
    rel_path = image_service.relative_to_app(dest, app_dir)
    trace = _build_item_trace(
        app_dir,
        result,
        raw_bytes=original_raw,
        width=width,
        height=height,
        suffix=suffix,
        default_mode="edit",
        cfg=cfg,
        source_item=source_item,
        source_items=source_items,
        aspect_ratio=aspect_ratio,
        combine_references=combine_references,
        reframed_to_square=True if reframed else None,
    )
    edit_meta: dict[str, Any] = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": result.get("mode", "edit"),
        "prompt": prompt,
    }
    if trace:
        edit_meta["trace"] = trace
    item = image_service.normalize_item(
        {
            "id": dest.stem,
            "path": rel_path,
            "local_path": rel_path,
            "preview_url": image_service.file_url(dest),
            "content_sha256": digest,
            "origin": "ai_generated",
            "usage": str((source_item or {}).get("usage") or result.get("usage") or "detail"),
            "platforms": result.get("platforms") or platform_values,
            "is_main": bool(result.get("is_main", False)),
            "selected": bool(result.get("selected", True)),
            "width": width,
            "height": height,
            "status": "ready",
            "note": "AI image edit",
            "derived_from_id": source_id,
            "provider": result.get("provider", ""),
            "target_language": str((source_item or {}).get("target_language") or ""),
            "raw": {"image_edit": edit_meta},
        },
        index,
        app_dir,
    )
    item["derived_from_id"] = source_id
    item["provider"] = str(result.get("provider") or "").strip()
    return item


def _result_sources(generated, selected, *, combine_references=False):
    by_id = {str(item["id"]): item for item in selected}
    for index, result in enumerate(generated):
        if not isinstance(result, dict):
            continue
        if len(selected) == 1:
            # 单图请求的可信来源由调用本身确定，与供应商回传的标识无关。
            source = selected[0]
        elif combine_references:
            source = None
        else:
            source = by_id.get(str(result.get("source_id") or ""))
            if source is None:
                raise ValueError("图片结果缺少有效原图标识，无法安全对应。")
        yield index, result, source


def translate_images(
    app_dir: Path | str,
    product: dict[str, Any],
    app_config: dict[str, Any] | None = None,
    target_language: str = DEFAULT_TARGET_LANGUAGE,
    platform: str = "mercadolibre",
    image_ids: list[str] | None = None,
    mode: str = "translate",
    provider: Provider | None = None,
) -> dict[str, Any]:
    """Run image translation/conversion and return image-pool ready items.

    ``provider`` is expected to return one or more dicts containing either
    ``bytes``, ``data_url``, ``b64_json``/``base64``, or a local ``path``.
    """
    config_error = ""
    try:
        cfg = ai_gateway.resolve_model_for_use_case(app_dir, app_config, "image.translate")
    except Exception as exc:
        cfg = {}
        config_error = str(exc)
    provider_name = str(cfg.get("provider") or cfg.get("name") or "OpenAI").strip() or "OpenAI"
    target = str(target_language or DEFAULT_TARGET_LANGUAGE).strip() or DEFAULT_TARGET_LANGUAGE
    requested_ids = [str(item).strip() for item in (image_ids or []) if str(item).strip()]
    if not requested_ids:
        return {
            "ok": False,
            "message": "请先勾选要翻译/重绘的图片。",
            "error": "请先勾选要翻译/重绘的图片。",
            "imagePoolItems": [],
            "source_image_ids": [],
            "language": target,
            "target_language": target,
            "provider": provider_name,
        }
    selected = select_source_images(product, requested_ids, platform)
    if not selected:
        return {
            "ok": False,
            "error": "没有可翻译的图片，请先采集或上传图片。",
            "imagePoolItems": [],
            "source_image_ids": requested_ids,
            "language": target,
            "target_language": target,
            "provider": provider_name,
        }

    prompt = build_translate_prompt(product, target, mode, app_dir, app_config)
    request = {
        "product": product,
        "images": selected,
        "image_ids": [str(item.get("id") or "") for item in selected],
        "target_language": target,
        "language": target,
        "platform": platform,
        "mode": mode,
        "prompt": prompt,
        "app_dir": str(app_dir),
    }
    if provider is None and not any(_local_source_path(app_dir, item) for item in selected):
        message = "当前图片翻译服务需要本地源图片，请先采集下载或上传图片后再翻译。"
        return {
            "ok": False,
            "message": message,
            "error": message,
            "prompt": prompt,
            "imagePoolItems": [],
            "source_image_ids": request["image_ids"],
            "language": target,
            "target_language": target,
            "provider": provider_name,
        }
    if provider is not None:
        generated = provider(cfg, request)
    else:
        generated = ai_gateway.edit_images(
            app_dir,
            app_config,
            "image.translate",
            prompt=prompt,
            images=selected,
            mode=mode,
            size=str(cfg.get("size") or DEFAULT_IMAGE_SIZE),
            quality=str(cfg.get("quality") or "medium"),
        )
    if not generated:
        api_key = ai_model_config.model_api_key(cfg)
        if config_error:
            message = f"当前未配置可用图片翻译模型：{config_error}"
        elif ai_model_config.model_connection_type(cfg) != ai_model_config.CONNECTION_TYPE_API:
            message = "浏览器图片翻译未返回图片，请检查登录状态、Canvas 页面和模型能力。"
        elif not api_key and cfg.get("api_location") != "desktop":
            message = "当前未配置图片翻译模型 API Key，请在系统设置中配置后使用。"
        elif provider is None:
            message = "图片模型没有返回图片，请检查模型是否支持图片生成/重绘，并确认 Base URL 使用 OpenAI 兼容的 /v1 地址。"
        else:
            message = "当前图片翻译服务尚未接入真实图片模型。"
        return {
            "ok": False,
            "message": message,
            "error": message,
            "prompt": prompt,
            "imagePoolItems": [],
            "source_image_ids": request["image_ids"],
            "language": target,
            "target_language": target,
            "provider": provider_name,
        }

    platform_values = image_service.normalize_platforms([platform]) or list(image_service.PLATFORMS)
    product_id = str(product.get("product_id") or "translated").strip() or "translated"
    items: list[dict[str, Any]] = []
    for index, result, source_item in _result_sources(generated, selected):
        items.append(_store_translated_item(
            app_dir,
            result,
            product_id,
            index,
            target,
            platform_values,
            source_item,
            cfg=cfg,
            source_items=selected,
        ))

    return {
        "ok": True,
        "provider": provider_name,
        "language": target,
        "target_language": target,
        "platform": platform,
        "mode": mode,
        "prompt": prompt,
        "source_image_ids": request["image_ids"],
        "imagePoolItems": items,
        "generated_count": len(items),
    }


def edit_images(
    app_dir: Path | str,
    product: dict[str, Any],
    app_config: dict[str, Any] | None = None,
    prompt: str = "",
    platform: str = "mercadolibre",
    image_ids: list[str] | None = None,
    provider: Provider | None = None,
    combine_references: bool = False,
    aspect_ratio: str = "",
    reframe_to_square: bool = False,
) -> dict[str, Any]:
    """Run image-to-image editing with the user's prompt and selected images."""

    user_prompt = build_image_edit_prompt(prompt)
    normalized_aspect_ratio = normalize_image_aspect_ratio(aspect_ratio)
    requested_ids = [str(item).strip() for item in (image_ids or []) if str(item).strip()]
    config_error = ""
    try:
        cfg = ai_gateway.resolve_model_for_use_case(app_dir, app_config, "image.translate")
    except Exception as exc:
        cfg = {}
        config_error = str(exc)
    provider_name = str(cfg.get("provider") or cfg.get("name") or "OpenAI").strip() or "OpenAI"
    if not user_prompt:
        return {
            "ok": False,
            "message": "图生图提示词不能为空。",
            "error": "图生图提示词不能为空。",
            "prompt": "",
            "imagePoolItems": [],
            "source_image_ids": requested_ids,
            "provider": provider_name,
        }
    if not requested_ids:
        return {
            "ok": False,
            "message": "请先勾选要用于图生图的图片。",
            "error": "请先勾选要用于图生图的图片。",
            "prompt": user_prompt,
            "imagePoolItems": [],
            "source_image_ids": [],
            "provider": provider_name,
        }

    selected = select_source_images(product, requested_ids, platform)
    if not selected:
        return {
            "ok": False,
            "message": "没有找到可编辑的源图片，请重新选择图片。",
            "error": "没有找到可编辑的源图片，请重新选择图片。",
            "prompt": user_prompt,
            "imagePoolItems": [],
            "source_image_ids": requested_ids,
            "provider": provider_name,
        }

    request = {
        "product": product,
        "images": selected,
        "image_ids": [str(item.get("id") or "") for item in selected],
        "platform": platform,
        "mode": "edit",
        "prompt": user_prompt,
        "aspect_ratio": normalized_aspect_ratio,
        "app_dir": str(app_dir),
    }
    if provider is None and not any(_local_source_path(app_dir, item) for item in selected):
        message = "当前图片编辑服务需要本地源图片，请先采集下载或上传图片后再使用图生图。"
        return {
            "ok": False,
            "message": message,
            "error": message,
            "prompt": user_prompt,
            "imagePoolItems": [],
            "source_image_ids": request["image_ids"],
            "provider": provider_name,
        }

    if provider is not None:
        generated = provider(cfg, request)
    else:
        generated = ai_gateway.edit_images(
            app_dir,
            app_config,
            "image.translate",
            prompt=user_prompt,
            images=selected,
            mode="edit",
            size=str(cfg.get("size") or DEFAULT_IMAGE_SIZE),
            quality=str(cfg.get("quality") or "medium"),
            combine_references=combine_references,
            aspect_ratio=normalized_aspect_ratio,
        )
    if not generated:
        api_key = ai_model_config.model_api_key(cfg)
        if config_error:
            message = f"当前未配置可用图片编辑模型：{config_error}"
        elif ai_model_config.model_connection_type(cfg) != ai_model_config.CONNECTION_TYPE_API:
            message = "浏览器修图未返回图片，请检查登录状态、Canvas 页面和模型能力。"
        elif not api_key and cfg.get("api_location") != "desktop":
            message = "当前未配置图片编辑模型 API Key，请在系统设置中配置后使用。"
        elif provider is None:
            message = "图片模型没有返回图片，请检查模型是否支持图片编辑，并确认 Base URL 使用 OpenAI 兼容的 /v1 地址。"
        else:
            message = "当前图片编辑服务尚未接入真实图片模型。"
        return {
            "ok": False,
            "message": message,
            "error": message,
            "prompt": user_prompt,
            "imagePoolItems": [],
            "source_image_ids": request["image_ids"],
            "provider": provider_name,
        }

    platform_values = image_service.normalize_platforms([platform]) or list(image_service.PLATFORMS)
    product_id = str(product.get("product_id") or "edited").strip() or "edited"
    items: list[dict[str, Any]] = []
    for index, result, source_item in _result_sources(generated, selected, combine_references=combine_references):
        items.append(_store_edited_item(
            app_dir,
            result,
            product_id,
            index,
            platform_values,
            user_prompt,
            source_item,
            cfg=cfg,
            source_items=selected,
            aspect_ratio=normalized_aspect_ratio,
            combine_references=combine_references,
            reframe_to_square=reframe_to_square,
        ))

    return {
        "ok": True,
        "provider": provider_name,
        "platform": platform,
        "mode": "edit",
        "prompt": user_prompt,
        "source_image_ids": request["image_ids"],
        "imagePoolItems": items,
        "generated_count": len(items),
    }
