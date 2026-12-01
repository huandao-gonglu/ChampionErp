"""开发态受控生图试跑服务（Dry-Run）：不写素材池、不改配置，默认禁用。"""

from __future__ import annotations

import base64
from copy import deepcopy
from io import BytesIO
import os
import re
from typing import Any

from PIL import Image

from erp_shared.browser_ai import (
    canvas_model_supports_thinking_level,
    is_canvas_model,
    normalize_canvas_thinking_level,
)
from erp_shared.image_trace import enrich_image_trace, normalize_image_aspect_ratio, normalize_image_trace
from erp_web.context import get_context

from . import ai_gateway, ai_model_config, image_input_optimizer, image_translate_service
from .desktop_connection_service import DesktopUnavailable, delegate_desktop_connection

DEV_DEBUG_TOKEN_ENV = "ERP_DEV_DEBUG_TOKEN"
MIN_DEV_DEBUG_TOKEN_LENGTH = 32
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,160}$")


def dev_debug_token() -> str:
    token = str(os.environ.get(DEV_DEBUG_TOKEN_ENV) or "").strip()
    return token if len(token) >= MIN_DEV_DEBUG_TOKEN_LENGTH else ""


def is_dev_debug_enabled() -> bool:
    return bool(dev_debug_token())


def _override_config_for_probe(
    app_config: dict[str, Any],
    *,
    model_id: str,
    model_override: str,
    has_thinking_override: bool,
    thinking_override: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    resolved = deepcopy(
        ai_model_config.resolve_ai_model(
            app_config,
            "image.translate",
            model_id=model_id,
        )
    )
    if model_override:
        if not _MODEL_NAME_RE.fullmatch(model_override):
            raise ValueError("模型名称格式无效。")
        resolved["model"] = model_override
    if has_thinking_override:
        if is_canvas_model(resolved):
            normalized_level = normalize_canvas_thinking_level(thinking_override)
            if normalized_level:
                resolved["thinking_level"] = normalized_level
            else:
                resolved.pop("thinking_level", None)
        else:
            resolved.pop("thinking_level", None)

    override_config = deepcopy(app_config if isinstance(app_config, dict) else {})
    models = list(ai_model_config.normalize_ai_models(override_config.get("ai_models")))
    resolved_id = str(resolved.get("id") or "")
    replaced = False
    for idx, item in enumerate(models):
        if str(item.get("id") or "") == resolved_id:
            models[idx] = resolved
            replaced = True
            break
    if not replaced:
        models.append(resolved)
    override_config["ai_models"] = models
    bindings = dict(override_config.get("ai_use_case_bindings") or {})
    bindings["image.translate"] = {"model_id": resolved_id}
    override_config["ai_use_case_bindings"] = bindings
    return override_config, resolved


def _probe_channel(cfg: dict[str, Any]) -> str:
    if is_canvas_model(cfg):
        return "gemini_canvas"
    conn = ai_model_config.model_connection_type(cfg)
    if conn == ai_model_config.CONNECTION_TYPE_API:
        style = str(cfg.get("api_style") or "").strip()
        return f"api:{style}" if style else "api"
    if conn == ai_model_config.CONNECTION_TYPE_BROWSER:
        provider = str(cfg.get("browser_provider") or "").strip()
        return f"browser:{provider}" if provider else "browser"
    return conn


def run_dev_image_probe(payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """在内存态覆盖模型/思考深度/画幅并执行单次试跑，返回图片与完整 trace。"""
    if not is_dev_debug_enabled():
        return {"ok": False, "error": "Not Found", "error_code": "NOT_FOUND"}, 404

    product_id = str(payload.get("product_id") or "").strip()
    source_image_ids = [
        str(item).strip()
        for item in (payload.get("source_image_ids") or [])
        if str(item).strip()
    ]
    prompt = str(payload.get("prompt") or "").strip()
    if not product_id or not source_image_ids or not prompt:
        return {"ok": False, "error": "product_id、source_image_ids 和 prompt 不能为空。"}, 400

    ctx = get_context()
    app_dir = ctx.paths.app_dir
    loaded = ctx.products.load_product_from_index(product_id, "")
    product = loaded[0] if isinstance(loaded, tuple) else loaded
    if not isinstance(product, dict) or not product.get("product_id"):
        return {"ok": False, "error": f"未找到商品：{product_id}", "error_code": "NOT_FOUND"}, 404

    selected = image_translate_service.select_source_images(product, source_image_ids)
    selected_by_id = {str(item.get("id") or ""): item for item in selected}
    ordered_selected = [selected_by_id[img_id] for img_id in source_image_ids if img_id in selected_by_id]
    if len(ordered_selected) != len(source_image_ids):
        missing = [img_id for img_id in source_image_ids if img_id not in selected_by_id]
        return {"ok": False, "error": f"商品素材池中未找到源图：{', '.join(missing)}"}, 400

    source_paths = [
        path
        for item in ordered_selected
        if (path := image_translate_service._local_source_path(app_dir, item)) is not None
    ]
    if len(source_paths) != len(ordered_selected):
        return {"ok": False, "error": "部分所选源图缺少本地文件，无法试跑。"}, 400

    app_config = ctx.config.load_app_config()
    model_id = str(payload.get("model_id") or "").strip()
    model_override = str(payload.get("model") or "").strip()
    has_thinking_override = "thinking_level" in payload
    thinking_override = str(payload.get("thinking_level") or "").strip()
    raw_aspect_ratio = str(payload.get("aspect_ratio") or "").strip()
    aspect_ratio = normalize_image_aspect_ratio(raw_aspect_ratio)
    if raw_aspect_ratio and raw_aspect_ratio.lower() != "auto" and not aspect_ratio:
        return {"ok": False, "error": f"不支持的画幅比例：{raw_aspect_ratio}"}, 400

    reframe_to_square = bool(payload.get("reframe_to_square", False))
    raw_max_output_tokens = payload.get("max_output_tokens")
    max_output_tokens = int(raw_max_output_tokens) if isinstance(raw_max_output_tokens, int) and not isinstance(raw_max_output_tokens, bool) else None
    raw_modalities = payload.get("response_modalities")
    response_modalities: tuple[str, ...] | None = None
    if isinstance(raw_modalities, list) and raw_modalities:
        cleaned_mods: list[str] = []
        for entry in raw_modalities:
            mod = str(entry or "").strip().upper()
            if mod not in {"TEXT", "IMAGE"}:
                return {"ok": False, "error": f"不支持的 response_modalities 值：{entry}"}, 400
            if mod not in cleaned_mods:
                cleaned_mods.append(mod)
        if "IMAGE" not in cleaned_mods:
            return {"ok": False, "error": "response_modalities 必须包含 IMAGE。"}, 400
        response_modalities = tuple(cleaned_mods)

    combine_references = bool(payload.get("combine_references", True))
    try:
        override_config, effective_model = _override_config_for_probe(
            app_config,
            model_id=model_id,
            model_override=model_override,
            has_thinking_override=has_thinking_override,
            thinking_override=thinking_override,
        )
    except (ValueError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}, 400

    raw_timeout = payload.get("timeout_seconds")
    if raw_timeout is not None:
        timeout_seconds = max(15, min(300, int(raw_timeout)))
    else:
        timeout_seconds = max(15, min(300, int(effective_model.get("timeout_seconds") or 180)))

    try:
        with delegate_desktop_connection():
            generated = ai_gateway.edit_images(
                app_dir,
                override_config,
                "image.translate",
                prompt=prompt,
                images=ordered_selected,
                mode="edit",
                model_id=str(effective_model.get("id") or ""),
                size=str(effective_model.get("size") or image_translate_service.DEFAULT_IMAGE_SIZE),
                quality=str(effective_model.get("quality") or "medium"),
                timeout_seconds=timeout_seconds,
                combine_references=combine_references,
                aspect_ratio=aspect_ratio,
                max_output_tokens=max_output_tokens,
                response_modalities=response_modalities,
            )
    except DesktopUnavailable as exc:
        err_body: dict[str, Any] = {"ok": False, "error": str(exc), "error_code": exc.code}
        err_trace = normalize_image_trace(getattr(exc, "trace", None))
        if err_trace:
            err_body["trace"] = err_trace
        return err_body, 409
    except (ValueError, RuntimeError) as exc:
        err_body = {"ok": False, "error": str(exc)}
        err_trace = normalize_image_trace(getattr(exc, "trace", None))
        if err_trace:
            err_body["trace"] = err_trace
        return err_body, 400

    channel = _probe_channel(effective_model)
    raw_thinking = str(effective_model.get("thinking_level") or "").strip()
    effective_thinking = (
        raw_thinking
        if raw_thinking and is_canvas_model(effective_model) and canvas_model_supports_thinking_level(effective_model.get("model"))
        else ""
    )

    output_images: list[dict[str, Any]] = []
    for item in generated or []:
        if not isinstance(item, dict):
            continue
        raw_bytes, suffix = image_translate_service._bytes_from_result(item)
        if not raw_bytes:
            continue
        width = height = 0
        mime = str(item.get("mime") or item.get("content_type") or "").split(";", 1)[0].strip()
        try:
            with Image.open(BytesIO(raw_bytes)) as opened:
                width, height = opened.size
                mime = mime or (Image.MIME.get(opened.format, "") if opened.format else "")
        except Exception:
            pass
        safe_suffix = image_translate_service._safe_suffix(suffix, mime)
        if not mime:
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".png": "image/png"}.get(safe_suffix, "image/png")
        reframed = False
        if reframe_to_square:
            raw_bytes, width, height, reframed = image_input_optimizer.expand_clean_studio_image_to_square(
                raw_bytes, mime=mime,
            )
        trace = enrich_image_trace(
            item.get("trace"),
            channel=channel,
            provider=str(item.get("provider") or effective_model.get("provider") or effective_model.get("name") or "").strip(),
            requested_model=str(effective_model.get("model") or "").strip(),
            mode=str(item.get("mode") or "edit").strip(),
            aspect_ratio=aspect_ratio,
            size=str(effective_model.get("size") or "").strip(),
            quality=str(effective_model.get("quality") or "").strip(),
            thinking_level=effective_thinking,
            combine_references=combine_references,
            reframed_to_square=True if reframed else None,
            source_paths=source_paths,
            result_bytes=raw_bytes,
            result_width=width,
            result_height=height,
            result_mime=mime,
        )
        output_images.append(
            {
                "mime": mime,
                "suffix": safe_suffix,
                "width": width,
                "height": height,
                "bytes": len(raw_bytes),
                "data": base64.b64encode(raw_bytes).decode("ascii"),
                "trace": trace,
            }
        )

    if not output_images:
        return {"ok": False, "error": "生图模型未返回有效图片。"}, 502

    return {
        "ok": True,
        "dry_run": True,
        "product_id": product_id,
        "source_image_ids": source_image_ids,
        "effective_model": {
            "id": str(effective_model.get("id") or ""),
            "connection_type": str(effective_model.get("connection_type") or ""),
            "model": str(effective_model.get("model") or ""),
            "thinking_level": effective_thinking,
        },
        "aspect_ratio": aspect_ratio,
        "images": output_images,
    }, 200


__all__ = [
    "DEV_DEBUG_TOKEN_ENV",
    "MIN_DEV_DEBUG_TOKEN_LENGTH",
    "dev_debug_token",
    "is_dev_debug_enabled",
    "run_dev_image_probe",
]
