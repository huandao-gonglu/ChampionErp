"""Pydantic message history 只读检查 API 与官方 UIMessage 派生读取。"""

from __future__ import annotations

import json
import logging
import urllib.parse

from erp_web.context import get_context
from erp_web.facades import ai_chat_facade
from erp_web.facades import image_facade
from erp_web.stores.pydantic_message_store import PydanticMessageStoreError

from .common import JsonRequestHandler


_logger = logging.getLogger(__name__)

CONVERSATIONS_PATH = "/api/v1/ai-work/conversations"
UI_MESSAGES_SUFFIX = "/ui-messages"
EVENTS_SUFFIX = "/events"
IMAGE_BATCH_SUFFIX = "/image-batch"
CONTEXT_USAGE_SUFFIX = "/context-usage"
GET_API_ROUTES = frozenset({CONVERSATIONS_PATH})


def _limit_param(params: dict[str, list[str]]) -> int:
    unknown = set(params) - {"limit"}
    if unknown:
        raise ValueError("AI Work 列表包含不支持的查询参数。")
    try:
        return max(1, min(int((params.get("limit") or ["50"])[0]), 200))
    except (TypeError, ValueError):
        raise ValueError("AI Work 列表 limit 必须是整数。") from None


def handle_conversation_list(handler: JsonRequestHandler, parsed: object) -> None:
    try:
        params = urllib.parse.parse_qs(parsed.query)
        scope = params.pop("scope", [""])[0]
        if scope not in ("", "all", "chats", "pinned"):
            raise ValueError("对话列表范围无效。")
        query = params.pop("q", [""])[0].strip() if scope else ""
        if len(query) > 200:
            raise ValueError("对话关键词不能超过 200 个字符。")
        offset = int(params.pop("offset", ["0"])[0])
        if offset < 0:
            raise ValueError("列表起始位置不能小于零。")
        limit = _limit_param(params)
    except ValueError as exc:
        handler.send_json(
            {
                "ok": False,
                "error": str(exc),
                "error_code": "PYDANTIC_MESSAGE_HISTORY_QUERY_INVALID",
            },
            400,
        )
        return
    if scope:
        rows = ai_chat_facade.named_conversations(
            limit + 1, offset, scope in ("chats", "pinned"), query, pinned_only=scope == "pinned",
        )
        handler.send_json({"ok": True, "conversations": rows[:limit], "has_more": len(rows) > limit})
        return
    summaries = get_context().pydantic_messages.list(limit=limit)
    handler.send_json(
        {
            "ok": True,
            "conversations": [
                {
                    "conversation_id": summary.conversation_id,
                    "created_at": summary.created_at,
                    "updated_at": summary.updated_at,
                }
                for summary in summaries
            ],
        }
    )


def _has_control_chars(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _conversation_id(path: str) -> str | None:
    """共享的 dependency-light ID 解码/校验：拒绝空值、斜杠、反斜杠和控制字符。"""

    suffix = path[len(CONVERSATIONS_PATH) :]
    if not suffix.startswith("/"):
        return None
    encoded = suffix[1:]
    if not encoded or "/" in encoded:
        return None
    conversation_id = urllib.parse.unquote(encoded).strip()
    if not conversation_id or "/" in conversation_id or "\\" in conversation_id:
        return None
    if _has_control_chars(conversation_id):
        return None
    return conversation_id


def _ui_messages_conversation_id(path: str) -> str | None:
    if not path.endswith(UI_MESSAGES_SUFFIX):
        return None
    return _conversation_id(path[: -len(UI_MESSAGES_SUFFIX)])


def handle_conversation(handler: JsonRequestHandler, parsed: object) -> None:
    conversation_id = _conversation_id(parsed.path)
    if conversation_id is None or parsed.query:
        handler.send_json({"ok": False, "error": "未知的 AI Work 操作。"}, 404)
        return
    try:
        history = get_context().pydantic_messages.get(conversation_id)
    except PydanticMessageStoreError as exc:
        handler.send_json(
            {
                "ok": False,
                "error": str(exc),
                "error_code": exc.code,
            },
            500,
        )
        return
    if history is None:
        handler.send_json({"ok": False, "error": "Pydantic 对话不存在。"}, 404)
        return
    handler.send_json(
        {
            "ok": True,
            "conversation_id": history.conversation_id,
            "created_at": history.created_at,
            "updated_at": history.updated_at,
            "messages": json.loads(history.messages_json),
        }
    )


def handle_conversation_ui_messages(
    handler: JsonRequestHandler,
    parsed: object,
) -> None:
    """用官方 Adapter 派生只读 UIMessage[]；route 不手写 Vercel part shape。"""

    conversation_id = _ui_messages_conversation_id(parsed.path)
    if conversation_id is None or parsed.query:
        handler.send_json({"ok": False, "error": "未知的 AI Work 操作。"}, 404)
        return
    result, status = ai_chat_facade.ui_messages_payload(conversation_id)
    handler.send_json(result, status)


def _events_conversation_id(path: str) -> str | None:
    if not path.endswith(EVENTS_SUFFIX):
        return None
    return _conversation_id(path[: -len(EVENTS_SUFFIX)])


def _event_cursor(query: str) -> tuple[int, bool | None]:
    params = urllib.parse.parse_qs(query, keep_blank_values=True)
    unknown = set(params) - {"after_history_version", "after_run_active"}
    if unknown:
        raise ValueError("事件订阅包含不支持的查询参数。")
    raw = (params.get("after_history_version") or ["0"])[0] or "0"
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError("after_history_version 必须是整数。") from None
    active = params.get("after_run_active")
    if active is not None and active not in (["0"], ["1"]):
        raise ValueError("after_run_active 必须为 0 或 1。")
    return max(0, value), (active == ["1"] if active is not None else None)


def handle_conversation_events(
    handler: JsonRequestHandler,
    parsed: object,
) -> None:
    """活动 conversation 的后台官方事件订阅（SSE）。"""

    conversation_id = _events_conversation_id(parsed.path)
    if conversation_id is None:
        handler.send_json({"ok": False, "error": "未知的 AI Work 操作。"}, 404)
        return
    try:
        after_history_version, after_run_active = _event_cursor(parsed.query)
    except ValueError as exc:
        handler.send_json(
            {
                "ok": False,
                "error": str(exc),
                "error_code": "AI_WORK_EVENTS_QUERY_INVALID",
            },
            400,
        )
        return
    stream = ai_chat_facade.build_conversation_event_stream(
        conversation_id,
        after_history_version=after_history_version,
        after_run_active=after_run_active,
    )
    handler.send_sse_headers(stream.sse_headers())
    try:
        stream.stream(handler.write_sse_chunk)
    except (BrokenPipeError, ConnectionResetError, OSError):
        # 客户端断开只结束当前订阅；不影响服务端 run 与 history 提交。
        pass
    except Exception:
        _logger.exception(
            "AI Work 事件订阅异常结束：%s",
            conversation_id,
        )


def handle_title(handler: JsonRequestHandler, parsed: object) -> None:
    key = _conversation_id(parsed.path[:-len("/title")])
    if key is None or parsed.query:
        handler.send_json({"ok": False, "error": "对话地址无效。"}, 400)
        return
    handler.send_json({"ok": True, **ai_chat_facade.conversation_title(key)})


def handle_image_batch(handler: JsonRequestHandler, parsed: object) -> None:
    conversation_id = _conversation_id(parsed.path[:-len(IMAGE_BATCH_SUFFIX)])
    if conversation_id is None or parsed.query:
        handler.send_json({"ok": False, "error": "未知的图片批次。"}, 404)
        return
    handler.send_json(image_facade.image_batch_payload(conversation_id))


def handle_conversation_context_usage(handler: JsonRequestHandler, parsed: object) -> None:
    """开发者/管理员只读上下文诊断视图。"""
    conversation_id = _conversation_id(parsed.path[:-len(CONTEXT_USAGE_SUFFIX)])
    if conversation_id is None or parsed.query:
        handler.send_json({"ok": False, "error": "未知的 AI Work 操作。"}, 404)
        return
    session = getattr(handler, "account_session", None)
    if session is not None and session.user.get("role") != "admin":
        handler.send_json({"ok": False, "error": "需要管理员权限。", "error_code": "FORBIDDEN"}, 403)
        return
    try:
        result, status = ai_chat_facade.conversation_context_usage(conversation_id)
    except PydanticMessageStoreError as exc:
        handler.send_json(
            {"ok": False, "error": str(exc), "error_code": exc.code},
            500,
        )
        return
    handler.send_json(result, status)


def handle_get(handler: JsonRequestHandler, parsed: object) -> bool:
    if parsed.path == CONVERSATIONS_PATH:
        handle_conversation_list(handler, parsed)
        return True
    if parsed.path.startswith(f"{CONVERSATIONS_PATH}/"):
        if parsed.path.endswith("/title"):
            handle_title(handler, parsed)
        elif parsed.path.endswith(IMAGE_BATCH_SUFFIX):
            handle_image_batch(handler, parsed)
        elif parsed.path.endswith(CONTEXT_USAGE_SUFFIX):
            handle_conversation_context_usage(handler, parsed)
        elif parsed.path.endswith(UI_MESSAGES_SUFFIX):
            handle_conversation_ui_messages(handler, parsed)
        elif parsed.path.endswith(EVENTS_SUFFIX):
            handle_conversation_events(handler, parsed)
        else:
            handle_conversation(handler, parsed)
        return True
    return False


GET_HANDLERS = {CONVERSATIONS_PATH: handle_conversation_list}
DYNAMIC_GET_HANDLERS = {
    f"{CONVERSATIONS_PATH}/<conversation_id>/title": handle_title,
    f"{CONVERSATIONS_PATH}/<conversation_id>{IMAGE_BATCH_SUFFIX}": handle_image_batch,
    f"{CONVERSATIONS_PATH}/<conversation_id>{CONTEXT_USAGE_SUFFIX}": handle_conversation_context_usage,
    f"{CONVERSATIONS_PATH}/": handle_conversation,
    f"{CONVERSATIONS_PATH}/<conversation_id>{UI_MESSAGES_SUFFIX}": (
        handle_conversation_ui_messages
    ),
    f"{CONVERSATIONS_PATH}/<conversation_id>{EVENTS_SUFFIX}": (
        handle_conversation_events
    ),
}
HANDLED_PATHS = frozenset(GET_HANDLERS) | frozenset(DYNAMIC_GET_HANDLERS)


__all__ = [
    "CONTEXT_USAGE_SUFFIX",
    "CONVERSATIONS_PATH",
    "DYNAMIC_GET_HANDLERS",
    "EVENTS_SUFFIX",
    "GET_HANDLERS",
    "GET_API_ROUTES",
    "HANDLED_PATHS",
    "UI_MESSAGES_SUFFIX",
    "handle_get",
]
