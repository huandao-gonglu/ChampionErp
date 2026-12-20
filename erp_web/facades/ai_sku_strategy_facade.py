"""对话框默认经营策略偏好的受信 UI 写入口；不暴露为模型工具。"""

from __future__ import annotations

from erp_web.context import get_context
from erp_web.schemas.ai_sku_strategy import (
    AI_SKU_STRATEGY_TEMPLATE_VERSION,
    normalize_ai_sku_strategy_default,
)


def save_sku_strategy_default_payload(body: dict) -> tuple[dict, int]:
    context = get_context()
    try:
        if not set(body) <= {"mode", "custom_note"} or "mode" not in body:
            raise ValueError("默认经营策略请求只能包含 mode 和可选 custom_note。")
        normalized = normalize_ai_sku_strategy_default(body)
        with context.chat_runs.input_guard():
            saved = context.config.save_ai_sku_strategy_default(normalized)
        return {
            "ok": True,
            **saved,
            "template_version": AI_SKU_STRATEGY_TEMPLATE_VERSION,
        }, 200
    except ValueError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "error_code": "AI_SKU_STRATEGY_INVALID",
        }, 400


__all__ = ["save_sku_strategy_default_payload"]
