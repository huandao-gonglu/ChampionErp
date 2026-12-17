"""跨生图通道（Gemini Canvas / API / 第三方网页绘图）共用的轻量执行追踪契约与差异度计算。"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

IMAGE_TRACE_VERSION = 1
SUSPECTED_UNCHANGED_MAD_THRESHOLD = 8.0
MAX_TRACE_TEXT_CHARS = 2000
VALID_IMAGE_ASPECT_RATIOS = frozenset({
    "1:1",
    "2:3",
    "3:2",
    "3:4",
    "4:3",
    "4:5",
    "5:4",
    "9:16",
    "16:9",
    "21:9",
})


def normalize_image_aspect_ratio(value: Any) -> str:
    text = str(value or "").strip()
    if not text or text.lower() == "auto":
        return ""
    return text if text in VALID_IMAGE_ASPECT_RATIOS else ""


def _clean_text(value: Any, *, limit: int = MAX_TRACE_TEXT_CHARS) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text[:limit]


def _clean_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _clean_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return round(parsed, 2) if parsed >= 0 else None


def _clean_usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for key in ("prompt_tokens", "output_tokens", "total_tokens", "thought_tokens", "invocation_rounds"):
        val = _clean_int(raw.get(key))
        if val is not None:
            result[key] = val
    return result


def _clean_request_params(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, Any] = {}
    for key in ("mode", "aspect_ratio", "size", "quality", "thinking_level"):
        text = _clean_text(raw.get(key), limit=64)
        if text:
            result[key] = text
    max_tokens = _clean_int(raw.get("max_output_tokens"))
    if max_tokens is not None and max_tokens > 0:
        result["max_output_tokens"] = max_tokens
    raw_modalities = raw.get("response_modalities")
    if isinstance(raw_modalities, (list, tuple)):
        cleaned_mods = [
            mod
            for item in raw_modalities[:4]
            if (mod := _clean_text(item, limit=16).upper()) in {"TEXT", "IMAGE"}
        ]
        if cleaned_mods:
            result["response_modalities"] = list(dict.fromkeys(cleaned_mods))
    if isinstance(raw.get("combine_references"), bool):
        result["combine_references"] = raw["combine_references"]
    if isinstance(raw.get("reframed_to_square"), bool):
        result["reframed_to_square"] = raw["reframed_to_square"]
    ref_count = _clean_int(raw.get("reference_count"))
    if ref_count is not None:
        result["reference_count"] = ref_count
    ref_sizes = raw.get("reference_sizes")
    if isinstance(ref_sizes, list):
        cleaned_sizes: list[list[int]] = []
        for item in ref_sizes[:12]:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                w, h = _clean_int(item[0]), _clean_int(item[1])
                if w and h:
                    cleaned_sizes.append([w, h])
        if cleaned_sizes:
            result["reference_sizes"] = cleaned_sizes
    return result


def _clean_output_info(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, Any] = {}
    for key in ("width", "height", "bytes"):
        val = _clean_int(raw.get(key))
        if val is not None:
            result[key] = val
    mime = _clean_text(raw.get("mime"), limit=64)
    if mime:
        result["mime"] = mime
    return result


def normalize_image_trace(raw: Any) -> dict[str, Any]:
    """将任意生图 Provider 回传的观测信息规整为统一安全结构（不含凭据、Cookie 或图片二进制）。"""
    if not isinstance(raw, dict):
        return {}
    trace: dict[str, Any] = {"version": IMAGE_TRACE_VERSION}
    for key, limit in (
        ("channel", 64),
        ("provider", 120),
        ("requested_model", 160),
        ("actual_model_version", 160),
        ("prompt_block_reason", 80),
        ("finish_reason", 80),
        ("response_id", 160),
        ("response_text", MAX_TRACE_TEXT_CHARS),
        ("revised_prompt", MAX_TRACE_TEXT_CHARS),
        ("thought_summary", MAX_TRACE_TEXT_CHARS),
    ):
        text = _clean_text(raw.get(key), limit=limit)
        if text:
            trace[key] = text

    for key in ("elapsed_ms", "attempts", "thought_image_count"):
        val = _clean_int(raw.get(key))
        if val is not None:
            trace[key] = val

    for key in ("has_thought_signature", "suspected_unchanged"):
        if isinstance(raw.get(key), bool):
            trace[key] = raw[key]

    reasons = raw.get("retried_reasons")
    if isinstance(reasons, list):
        cleaned_reasons = [_clean_text(item, limit=80) for item in reasons[:8]]
        cleaned_reasons = [item for item in cleaned_reasons if item]
        if cleaned_reasons:
            trace["retried_reasons"] = cleaned_reasons

    request_params = _clean_request_params(raw.get("request_params"))
    if request_params:
        trace["request_params"] = request_params

    usage = _clean_usage(raw.get("usage"))
    if usage:
        trace["usage"] = usage

    output = _clean_output_info(raw.get("output"))
    if output:
        trace["output"] = output

    mad = _clean_float(raw.get("source_diff_mad"))
    if mad is not None:
        trace["source_diff_mad"] = mad
        if "suspected_unchanged" not in trace:
            trace["suspected_unchanged"] = mad < SUSPECTED_UNCHANGED_MAD_THRESHOLD

    return trace if len(trace) > 1 else {}


def _open_rgb_image(source: Path | bytes | None) -> Image.Image | None:
    if source is None:
        return None
    try:
        if isinstance(source, Path):
            if not source.is_file():
                return None
            with Image.open(source) as opened:
                return opened.convert("RGB")
        if isinstance(source, (bytes, bytearray)) and source:
            with Image.open(BytesIO(source)) as opened:
                return opened.convert("RGB")
    except Exception:
        return None
    return None


def image_dimensions_from_path(path: Path) -> list[int] | None:
    try:
        if not path.is_file():
            return None
        with Image.open(path) as opened:
            w, h = opened.size
            if w > 0 and h > 0:
                return [int(w), int(h)]
    except Exception:
        return None
    return None


def compute_image_diff_mad(source: Path | bytes | None, result: Path | bytes | None) -> float | None:
    """计算两张图缩放到 128×128 后的 RGB 平均绝对像素差（0~255），用于识别疑似原图直出。"""
    src_img = _open_rgb_image(source)
    res_img = _open_rgb_image(result)
    if src_img is None or res_img is None:
        return None
    try:
        diff = ImageChops.difference(
            src_img.resize((128, 128), Image.Resampling.BILINEAR),
            res_img.resize((128, 128), Image.Resampling.BILINEAR),
        )
        mean = ImageStat.Stat(diff).mean
        return round(sum(mean) / len(mean), 2) if mean else None
    except Exception:
        return None


def enrich_image_trace(
    provider_trace: Any,
    *,
    channel: str = "",
    provider: str = "",
    requested_model: str = "",
    mode: str = "",
    aspect_ratio: str = "",
    size: str = "",
    quality: str = "",
    thinking_level: str = "",
    combine_references: bool | None = None,
    reframed_to_square: bool | None = None,
    source_paths: list[Path] | None = None,
    result_bytes: bytes = b"",
    result_width: int = 0,
    result_height: int = 0,
    result_mime: str = "",
) -> dict[str, Any]:
    """在统一落盘层补齐各通道共有元数据与单原图差异度指标。"""
    base = dict(provider_trace) if isinstance(provider_trace, dict) else {}
    req_params = dict(base.get("request_params")) if isinstance(base.get("request_params"), dict) else {}
    paths = [p for p in (source_paths or []) if isinstance(p, Path) and p.is_file()]

    if mode and not req_params.get("mode"):
        req_params["mode"] = mode
    norm_ratio = normalize_image_aspect_ratio(aspect_ratio)
    if norm_ratio and not req_params.get("aspect_ratio"):
        req_params["aspect_ratio"] = norm_ratio
    if size and not req_params.get("size"):
        req_params["size"] = size
    if quality and not req_params.get("quality"):
        req_params["quality"] = quality
    if thinking_level and not req_params.get("thinking_level"):
        req_params["thinking_level"] = thinking_level
    if isinstance(combine_references, bool) and "combine_references" not in req_params:
        req_params["combine_references"] = combine_references
    if isinstance(reframed_to_square, bool):
        req_params["reframed_to_square"] = reframed_to_square
    if paths:
        if "reference_count" not in req_params:
            req_params["reference_count"] = len(paths)
        if "reference_sizes" not in req_params:
            sizes = [dim for p in paths if (dim := image_dimensions_from_path(p))]
            if sizes:
                req_params["reference_sizes"] = sizes

    output = dict(base.get("output")) if isinstance(base.get("output"), dict) else {}
    if result_width > 0 and "width" not in output:
        output["width"] = result_width
    if result_height > 0 and "height" not in output:
        output["height"] = result_height
    if result_bytes and "bytes" not in output:
        output["bytes"] = len(result_bytes)
    if result_mime and "mime" not in output:
        output["mime"] = result_mime

    merged: dict[str, Any] = {
        **base,
        "channel": base.get("channel") or channel,
        "provider": base.get("provider") or provider,
        "requested_model": base.get("requested_model") or requested_model,
        "request_params": req_params,
        "output": output,
    }
    if len(paths) == 1 and result_bytes and "source_diff_mad" not in merged:
        mad = compute_image_diff_mad(paths[0], result_bytes)
        if mad is not None:
            merged["source_diff_mad"] = mad
            merged["suspected_unchanged"] = mad < SUSPECTED_UNCHANGED_MAD_THRESHOLD

    return normalize_image_trace(merged)


__all__ = [
    "IMAGE_TRACE_VERSION",
    "MAX_TRACE_TEXT_CHARS",
    "SUSPECTED_UNCHANGED_MAD_THRESHOLD",
    "VALID_IMAGE_ASPECT_RATIOS",
    "compute_image_diff_mad",
    "enrich_image_trace",
    "image_dimensions_from_path",
    "normalize_image_aspect_ratio",
    "normalize_image_trace",
]
