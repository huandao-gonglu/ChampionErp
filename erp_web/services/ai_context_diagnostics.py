"""主对话上下文构成诊断与压缩事件只读观测（不改写原生历史）。"""

from __future__ import annotations

from collections import Counter, OrderedDict
from datetime import datetime, timezone
import json
import threading
from typing import Any, Mapping, Sequence

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

_DEFAULT_CONTEXT_WINDOW = 200_000

_MAX_TRACKED_CONVERSATIONS = 200
_MAX_COMPACTION_RECORDS_PER_CONVERSATION = 50
_COMPACTION_LOCK = threading.RLock()
_COMPACTION_LOG: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

_CATEGORY_LABELS = {
    "system_instructions": "系统指令",
    "thinking": "模型思考",
    "assistant_text": "AI 正文",
    "user_prompt": "用户输入",
    "retry_prompt": "重试提示",
    "system_prompt": "系统公告",
}


def record_compaction_event(
    conversation_id: str,
    *,
    tier: str,
    strategy: str,
    before_tokens: int,
    after_tokens: int,
    replaced_start: int,
    replaced_end: int,
    stage: str = "",
    detail: str = "",
) -> dict[str, Any]:
    """在进程内有界环形缓冲中记录单次压缩事件，绝不写回持久化对话历史。"""
    key = str(conversation_id or "").strip()
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "tier": str(tier or "").strip(),
        "strategy": str(strategy or "").strip(),
        "stage": str(stage or "").strip(),
        "before_tokens": max(0, int(before_tokens or 0)),
        "after_tokens": max(0, int(after_tokens or 0)),
        "reclaimed_tokens": max(0, int(before_tokens or 0) - int(after_tokens or 0)),
        "replaced_range": [max(0, int(replaced_start)), max(0, int(replaced_end))],
        "detail": str(detail or "").strip()[:240],
    }
    if not key:
        return record
    with _COMPACTION_LOCK:
        entries = _COMPACTION_LOG.get(key)
        if entries is None:
            entries = []
            _COMPACTION_LOG[key] = entries
        else:
            _COMPACTION_LOG.move_to_end(key)
        entries.append(record)
        if len(entries) > _MAX_COMPACTION_RECORDS_PER_CONVERSATION:
            del entries[: len(entries) - _MAX_COMPACTION_RECORDS_PER_CONVERSATION]
        while len(_COMPACTION_LOG) > _MAX_TRACKED_CONVERSATIONS:
            _COMPACTION_LOG.popitem(last=False)
    return record


def get_compaction_events(conversation_id: str) -> list[dict[str, Any]]:
    key = str(conversation_id or "").strip()
    if not key:
        return []
    with _COMPACTION_LOCK:
        return [dict(item) for item in _COMPACTION_LOG.get(key, ())]


def clear_compaction_events(conversation_id: str | None = None) -> None:
    with _COMPACTION_LOCK:
        if conversation_id is None:
            _COMPACTION_LOG.clear()
        else:
            _COMPACTION_LOG.pop(str(conversation_id or "").strip(), None)


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def resolve_model_context_window(
    app_config: Mapping[str, Any] | None = None,
    *,
    model_name: str = "",
    model_config: Mapping[str, Any] | None = None,
) -> tuple[int, bool]:
    """解析模型上下文窗口（tokens, resolved），优先读取模型配置，再回落官方 genai-prices。"""
    for cfg in (model_config,):
        if isinstance(cfg, Mapping):
            for field in ("context_window", "max_input_tokens", "context_length"):
                if (window := _positive_int(cfg.get(field))) is not None:
                    return window, True
    normalized = str(model_name or "").strip().lower()
    if isinstance(app_config, Mapping) and normalized:
        raw_models = app_config.get("ai_models")
        models = raw_models.get("models") if isinstance(raw_models, Mapping) else raw_models
        if isinstance(models, Sequence) and not isinstance(models, (str, bytes)):
            for entry in models:
                if not isinstance(entry, Mapping):
                    continue
                candidates = {
                    str(entry.get(key) or "").strip().lower()
                    for key in ("model", "name", "id")
                }
                if normalized in candidates:
                    for field in ("context_window", "max_input_tokens", "context_length"):
                        if (window := _positive_int(entry.get(field))) is not None:
                            return window, True
    if model_name:
        from .ai_context_compaction import resolve_harness_context_window

        resolved = resolve_harness_context_window(str(model_name))
        if resolved is not None and resolved > 0:
            return resolved, True
    return _DEFAULT_CONTEXT_WINDOW, False


def _value_chars(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return len(str(value))


def _category_label(key: str) -> str:
    if key in _CATEGORY_LABELS:
        return _CATEGORY_LABELS[key]
    if key.startswith("tool_call:"):
        return f"调用参数 · {key.split(':', 1)[1]}"
    if key.startswith("tool_return:"):
        return f"工具结果 · {key.split(':', 1)[1]}"
    return key


def _category_group(key: str) -> str:
    if key.startswith("tool_call:"):
        return "tool_call"
    if key.startswith("tool_return:"):
        return "tool_return"
    return key


def _accumulate_message_chars(
    message: ModelMessage,
    counts: Counter[str],
    latest_instructions_chars: int,
) -> tuple[int, list[str]]:
    tool_calls: list[str] = []
    if isinstance(message, ModelRequest):
        instructions = getattr(message, "instructions", None)
        if isinstance(instructions, str) and instructions:
            latest_instructions_chars = len(instructions)
    for part in getattr(message, "parts", ()) or ():
        if isinstance(part, ToolCallPart):
            name = str(part.tool_name or "unknown")
            tool_calls.append(name)
            counts[f"tool_call:{name}"] += _value_chars(part.args)
        elif isinstance(part, ToolReturnPart):
            name = str(part.tool_name or "unknown")
            counts[f"tool_return:{name}"] += _value_chars(part.content)
        elif isinstance(part, ThinkingPart):
            counts["thinking"] += _value_chars(part.content)
        elif isinstance(part, TextPart):
            counts["assistant_text"] += _value_chars(part.content)
        elif isinstance(part, UserPromptPart):
            counts["user_prompt"] += _value_chars(part.content)
        elif isinstance(part, RetryPromptPart):
            counts["retry_prompt"] += _value_chars(part.content)
        elif isinstance(part, SystemPromptPart):
            counts["system_prompt"] += _value_chars(part.content)
    return latest_instructions_chars, tool_calls


def _build_breakdown(
    counts: Counter[str],
    instructions_chars: int,
    reference_tokens: int,
) -> tuple[int, list[dict[str, Any]]]:
    merged = Counter(counts)
    if instructions_chars > 0:
        merged["system_instructions"] = instructions_chars
    total_chars = sum(merged.values())
    items: list[dict[str, Any]] = []
    for key, chars in merged.most_common():
        if chars <= 0:
            continue
        share = chars / total_chars if total_chars > 0 else 0.0
        estimated_tokens = (
            round(reference_tokens * share)
            if reference_tokens > 0
            else max(1, round(chars / 3))
        )
        items.append(
            {
                "key": key,
                "group": _category_group(key),
                "label": _category_label(key),
                "chars": chars,
                "share": round(share, 4),
                "estimated_tokens": estimated_tokens,
            }
        )
    return total_chars, items


def build_context_diagnostics(
    conversation_id: str,
    messages: Sequence[ModelMessage],
    *,
    app_config: Mapping[str, Any] | None = None,
    compactions: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据原生 ModelMessage 历史构建只读上下文诊断视图。"""
    counts: Counter[str] = Counter()
    latest_instructions_chars = 0
    timeline: list[dict[str, Any]] = []
    total_input = 0
    total_output = 0
    total_cache_read = 0
    total_cache_write = 0
    latest_input = 0
    latest_cache_read = 0
    latest_model = ""
    step = 0

    for idx, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            step += 1
            usage = getattr(message, "usage", None)
            input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
            output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
            cache_read = int(getattr(usage, "cache_read_tokens", 0) or 0)
            cache_write = int(getattr(usage, "cache_write_tokens", 0) or 0)
            model_name = str(getattr(message, "model_name", "") or "")
            total_input += input_tokens
            total_output += output_tokens
            total_cache_read += cache_read
            total_cache_write += cache_write
            if input_tokens > 0:
                latest_input = input_tokens
                latest_cache_read = cache_read
            if model_name:
                latest_model = model_name
            history_chars, step_breakdown = _build_breakdown(
                counts, latest_instructions_chars, input_tokens
            )
            latest_instructions_chars, tool_calls = _accumulate_message_chars(
                message, counts, latest_instructions_chars
            )
            timestamp = getattr(message, "timestamp", None)
            ts_str = (
                timestamp.isoformat().replace("+00:00", "Z")
                if hasattr(timestamp, "isoformat")
                else str(timestamp or "")
            )
            cache_hit_rate = (
                round(cache_read / input_tokens, 4) if input_tokens > 0 else 0.0
            )
            timeline.append(
                {
                    "step": step,
                    "message_index": idx,
                    "timestamp": ts_str,
                    "model_name": model_name,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cache_read_tokens": cache_read,
                    "cache_write_tokens": cache_write,
                    "cache_hit_rate": cache_hit_rate,
                    "history_chars": history_chars,
                    "tool_calls": tool_calls,
                    "top_items": step_breakdown[:4],
                }
            )
        else:
            latest_instructions_chars, _ = _accumulate_message_chars(
                message, counts, latest_instructions_chars
            )

    total_chars, breakdown = _build_breakdown(
        counts, latest_instructions_chars, latest_input
    )
    window_tokens, window_resolved = resolve_model_context_window(
        app_config, model_name=latest_model
    )
    used_tokens = latest_input if latest_input > 0 else (round(total_chars / 3) if total_chars > 0 else 0)
    used_fraction = round(used_tokens / window_tokens, 4) if window_tokens > 0 else 0.0
    overall_cache_hit = (
        round(total_cache_read / total_input, 4) if total_input > 0 else 0.0
    )
    compaction_records = (
        [dict(item) for item in compactions]
        if compactions is not None
        else get_compaction_events(conversation_id)
    )
    return {
        "ok": True,
        "conversation_id": str(conversation_id or ""),
        "summary": {
            "model_name": latest_model,
            "message_count": len(messages),
            "request_count": len(timeline),
            "used_tokens": used_tokens,
            "window_tokens": window_tokens,
            "window_resolved": window_resolved,
            "used_fraction": used_fraction,
            "latest_input_tokens": latest_input,
            "latest_cache_read_tokens": latest_cache_read,
            "latest_cache_hit_rate": (
                round(latest_cache_read / latest_input, 4) if latest_input > 0 else 0.0
            ),
            "total_input_tokens": total_input,
            "total_output_tokens": total_output,
            "total_cache_read_tokens": total_cache_read,
            "total_cache_write_tokens": total_cache_write,
            "overall_cache_hit_rate": overall_cache_hit,
            "history_chars": total_chars,
            "compaction_count": len(compaction_records),
        },
        "breakdown": breakdown,
        "timeline": timeline,
        "compactions": compaction_records,
    }


__all__ = [
    "build_context_diagnostics",
    "clear_compaction_events",
    "get_compaction_events",
    "record_compaction_event",
    "resolve_model_context_window",
]
