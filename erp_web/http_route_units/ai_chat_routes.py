"""POST /api/v1/ai-chat/runs 的薄路由：预流校验 + 官方 SSE 写入。

路由不导入 Adapter，也不装配 Agent；流生命周期由 facade 返回的 run 持有。
开始输出 SSE 后，异常只能结束连接或成为官方 error chunk，绝不再追加 JSON。
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
import logging
import urllib.parse

from erp_web.facades import ai_chat_facade
from erp_web.http_request import safe_json_body_with_raw
from erp_web.schemas.requests import validate_request_payload
from erp_web.services.vercel_ai_ui_service import (
    AcceptedChatInput,
    VercelUiProtocolError,
)

from .common import JsonRequestHandler


_logger = logging.getLogger(__name__)

CHAT_RUNS_PATH = "/api/v1/ai-chat/runs"
CHAT_CANCEL_PATH = "/api/v1/ai-chat/cancel"
CHAT_FORK_PATH = "/api/v1/ai-chat/fork"
CHAT_DESKTOP_RESUME_PATH = "/api/v1/ai-chat/desktop-resume"


def handle_chat_run(handler: JsonRequestHandler) -> None:
    payload, raw_body = safe_json_body_with_raw(handler)
    validate_request_payload(payload, endpoint=handler.path)
    try:
        run = ai_chat_facade.run_chat_stream(
            raw_body,
            approval_token=str(
                getattr(handler, "headers", {}).get("X-Approval-Token", "")
            ),
        )
    except VercelUiProtocolError as exc:
        handler.send_json(
            {
                "ok": False,
                "error": str(exc),
                "error_code": exc.code,
            },
            exc.status_code,
        )
        return
    if isinstance(run, AcceptedChatInput):
        handler.send_json({"ok": True, **asdict(run)}, 202)
        return
    # registry 已领取；请求中断时持久收件箱交由后台投递。
    # 或创建 loop 的任何失败都必须进入确定性收尾（claim failed + 释放 run
    # lock），否则 conversation 永久锁死（后续请求全部 AI_CHAT_RUN_ACTIVE）。
    # stream 一旦启动，收尾由进程级 runner 上的 producer 负责，此处不重复。
    try:
        handler.send_sse_headers(run.sse_headers())
    except BaseException:
        run.abort_before_stream()
        raise
    try:
        loop = asyncio.new_event_loop()
    except BaseException:
        run.abort_before_stream()
        raise
    try:
        loop.run_until_complete(run.stream(handler.write_sse_chunk))
    except Exception:
        # stream() 在提交 producer 之前失败时已自行执行 abort_before_stream；
        # 提交之后的异常由 producer 收尾，这里只记录。
        _logger.exception("AI chat SSE 流异常结束：%s", run.conversation_id)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()


def handle_chat_cancel(handler: JsonRequestHandler) -> None:
    payload, _ = safe_json_body_with_raw(handler)
    payload = validate_request_payload(payload, endpoint=handler.path)
    try:
        result = ai_chat_facade.cancel_chat_run(payload["id"], payload["message_id"])
    except VercelUiProtocolError as exc:
        handler.send_json({"ok": False, "error": str(exc), "error_code": exc.code}, exc.status_code)
        return
    handler.send_json(result, 200)


def handle_queue_action(handler: JsonRequestHandler) -> None:
    payload, _ = safe_json_body_with_raw(handler)
    payload = validate_request_payload(payload, endpoint=handler.path)
    try:
        result = ai_chat_facade.update_queued_message(payload["id"], payload["message_id"], payload["action"])
    except VercelUiProtocolError as exc:
        handler.send_json({"ok": False, "error": str(exc), "error_code": exc.code}, exc.status_code)
        return
    handler.send_json(result, 200)


def handle_chat_manage(handler: JsonRequestHandler) -> None:
    payload, _ = safe_json_body_with_raw(handler)
    payload = validate_request_payload(payload, endpoint=handler.path)
    try:
        result = ai_chat_facade.manage_conversation(payload["id"], payload["action"], payload.get("title"))
    except VercelUiProtocolError as exc:
        handler.send_json({"ok": False, "error": str(exc), "error_code": exc.code}, exc.status_code)
        return
    handler.send_json(result, 200)


def handle_chat_fork(handler: JsonRequestHandler) -> None:
    payload, _ = safe_json_body_with_raw(handler)
    payload = validate_request_payload(payload, endpoint=handler.path)
    try:
        result = ai_chat_facade.fork_chat_conversation(payload["id"], payload["message_id"])
    except VercelUiProtocolError as exc:
        handler.send_json({"ok": False, "error": str(exc), "error_code": exc.code}, exc.status_code)
        return
    handler.send_json(result, 200)


def handle_desktop_resume(handler: JsonRequestHandler) -> None:
    payload, _ = safe_json_body_with_raw(handler)
    payload = validate_request_payload(payload, endpoint=handler.path)
    try:
        result = ai_chat_facade.resolve_desktop_calls(
            payload["id"],
            payload["action"],
            tool_call_ids=payload.get("tool_call_ids"),
            reason=str(payload.get("reason") or ""),
        )
    except VercelUiProtocolError as exc:
        handler.send_json({"ok": False, "error": str(exc), "error_code": exc.code}, exc.status_code)
        return
    handler.send_json(result, 200)


POST_HANDLERS = {
    "/api/v1/ai-chat/manage": handle_chat_manage,
    "/api/v1/ai-chat/queue": handle_queue_action,
    CHAT_RUNS_PATH: handle_chat_run,
    CHAT_CANCEL_PATH: handle_chat_cancel,
    CHAT_FORK_PATH: handle_chat_fork,
    CHAT_DESKTOP_RESUME_PATH: handle_desktop_resume,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)


def handle_post(handler: JsonRequestHandler, parsed: urllib.parse.ParseResult) -> bool:
    route_handler = POST_HANDLERS.get(parsed.path)
    if route_handler is None:
        return False
    route_handler(handler)
    return True


__all__ = [
    "CHAT_RUNS_PATH",
    "CHAT_CANCEL_PATH",
    "CHAT_FORK_PATH",
    "CHAT_DESKTOP_RESUME_PATH",
    "HANDLED_PATHS",
    "POST_HANDLERS",
    "handle_post",
    "handle_chat_cancel",
]
