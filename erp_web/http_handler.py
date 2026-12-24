# -*- coding: utf-8 -*-
from __future__ import annotations

import contextvars
import gzip
import json
import logging
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from erp_web.release_guard import release_guard
from . import http_routes
from .http_request import safe_binary_body, safe_json_body
from .services.desktop_version_policy import minimum_update
from .services.account_request import CALLBACK_GET_PATHS, authenticated_request

access_logger = logging.getLogger("erp.access")
response_logger = logging.getLogger("erp.http.response")
_REQUEST_LINE_PATTERN = re.compile(
    r"(?P<method>[A-Z]+)\s+(?P<target>\S+)\s+(?P<version>HTTP/\d(?:\.\d)?)"
)
_SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|authorization|access[_-]?token|refresh[_-]?token|"
    r"password|secret|cookie)\b\s*[:=]\s*([^\s,;]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_SENSITIVE_QUERY_PATTERN = re.compile(
    r"(?i)([?&](?:code|token|key|secret|state)=)[^&\s]+"
)


def _without_query_from_request_line(value: Any) -> str:
    """从访问日志中的 HTTP request-line 移除 query，保留可诊断的 path。"""

    text = str(value)

    def replace(match: re.Match[str]) -> str:
        target = match.group("target")
        path = urllib.parse.urlsplit(target).path or "/"
        return f"{match.group('method')} {path} {match.group('version')}"

    return _REQUEST_LINE_PATTERN.sub(replace, text)


def _safe_log_text(value: Any, *, limit: int = 500) -> str:
    """压缩并脱敏可诊断文本，禁止把凭据写入普通日志。"""

    text = " ".join(str(value or "").split())
    text = _BEARER_PATTERN.sub("Bearer [REDACTED]", text)
    text = _SENSITIVE_ASSIGNMENT_PATTERN.sub(r"\1=[REDACTED]", text)
    text = _SENSITIVE_QUERY_PATTERN.sub(r"\1[REDACTED]", text)
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _response_diagnostics(data: Any) -> dict[str, Any]:
    """只投影稳定错误字段，不记录任意响应正文。"""

    if not isinstance(data, dict):
        return {
            "ok": None,
            "error_code": "",
            "error_stage": "",
            "retryable": None,
            "message": "",
        }
    failure = data.get("failure") if isinstance(data.get("failure"), dict) else {}
    return {
        "ok": data.get("ok") if isinstance(data.get("ok"), bool) else None,
        "error_code": _safe_log_text(
            data.get("error_code") or failure.get("code"),
            limit=120,
        ),
        "error_stage": _safe_log_text(failure.get("stage"), limit=80),
        "retryable": (
            failure.get("retryable")
            if isinstance(failure.get("retryable"), bool)
            else None
        ),
        "message": _safe_log_text(
            data.get("error") or data.get("message") or failure.get("message")
        ),
    }


# 已接任务所需的桌面回执、进度读取和用户停止操作，在等待期间仍可用。
_DRAIN_ALLOWED_POST_PATHS = frozenset({
    "/api/desktop/connect", "/api/desktop/poll", "/api/desktop/asset", "/api/desktop/result",
    "/api/desktop/video/progress", "/api/desktop/video/read", "/api/desktop/video/write", "/api/desktop/video/report",
    "/api/desktop/disconnect", "/api/v1/ai-chat/cancel", "/api/wechat/verify",
    "/api/draft-images/state", "/api/load-draft", "/api/load-product",
    "/api/account/login", "/api/account/logout", "/api/internal/newapi/session", "/api/internal/newapi/user",
})


# 查询使用原有持久化确认计划；发布可中断一次回读，不影响已经受理的写入。
_CONFIRMATION_READS = frozenset({"/api/tasks/check", "/api/publish-bus/reconcile", "/api/online-products/reconcile"})


class Handler(BaseHTTPRequestHandler):
    def end_headers(self) -> None:
        cookie = getattr(self, "account_set_cookie", "")
        if cookie:
            self.send_header("Set-Cookie", cookie)
            self.account_set_cookie = ""
        req_path = urllib.parse.urlsplit(self.path).path
        has_cache_control = any(
            line.lower().startswith(b"cache-control:")
            for line in getattr(self, "_headers_buffer", [])
        )
        if not req_path.startswith("/assets/") and not (
            req_path in {"/file", "/api/drafts-index", "/api/products-index"} and has_cache_control
        ):
            self._headers_buffer = [line for line in getattr(self, "_headers_buffer", []) if not line.lower().startswith(b"cache-control:")]
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        safe_args = tuple(
            _without_query_from_request_line(arg) if isinstance(arg, str) else arg
            for arg in args
        )
        try:
            message = format % safe_args
        except TypeError:
            message = format
        message = _without_query_from_request_line(message)
        access_logger.info("%s - %s", self.address_string(), message)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """写访问日志，但不记录可能包含 OAuth code/秘密的 query。"""

        path = urllib.parse.urlsplit(getattr(self, "path", "")).path or "/"
        self.log_message(
            '"%s %s %s" %s %s',
            getattr(self, "command", ""),
            path,
            getattr(self, "request_version", ""),
            code,
            size,
        )

    def _accepts_gzip(self) -> bool:
        headers = getattr(self, "headers", None)
        if headers is None or not hasattr(headers, "get"):
            return False
        raw_header = str(headers.get("Accept-Encoding", "") or "")
        for part in raw_header.split(","):
            tokens = [item.strip().lower() for item in part.split(";") if item.strip()]
            if not tokens or tokens[0] != "gzip":
                continue
            q_value = 1.0
            for param in tokens[1:]:
                if param.startswith("q="):
                    try:
                        q_value = float(param[2:])
                    except ValueError:
                        q_value = 0.0
            if q_value > 0:
                return True
        return False

    def send_json(
        self,
        data: Any,
        status: int = 200,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._log_json_response(data, status)
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        use_gzip = False
        if len(raw) >= 1024 and self._accepts_gzip():
            compressed = gzip.compress(raw, compresslevel=5)
            if len(compressed) < len(raw):
                raw = compressed
                use_gzip = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(raw)))
        for keyword, value in (extra_headers or {}).items():
            self.send_header(keyword, value)
        self.end_headers()
        self.wfile.write(raw)

    def send_binary(
        self,
        raw: bytes,
        *,
        content_type: str,
        filename: str = "",
        extra_headers: dict[str, str] | None = None,
        status: int = 200,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        if filename:
            ascii_fallback = re.sub(r"[^A-Za-z0-9_.-]+", "_", filename).strip("._") or "download.bin"
            encoded = urllib.parse.quote(filename, safe="")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}',
            )
        for keyword, value in (extra_headers or {}).items():
            self.send_header(keyword, value)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_file_stream(
        self,
        file_path: Path | str,
        *,
        content_type: str,
        filename: str = "",
        extra_headers: dict[str, str] | None = None,
        chunk_size: int = 64 * 1024,
    ) -> None:
        """从磁盘分块流式发送文件，支持 Range 断点续传并避免大文件占用内存。"""
        target = Path(file_path)
        total_size = target.stat().st_size
        start = 0
        end = total_size - 1
        status = 200

        range_header = str(getattr(self, "headers", {}).get("Range", "") or "").strip()
        if range_header.lower().startswith("bytes=") and total_size > 0:
            spec = range_header[6:].split(",", 1)[0].strip()
            if "-" in spec:
                raw_start, raw_end = spec.split("-", 1)
                raw_start, raw_end = raw_start.strip(), raw_end.strip()
                valid = True
                if not raw_start and raw_end.isdigit():
                    suffix_len = int(raw_end)
                    if suffix_len <= 0:
                        valid = False
                    else:
                        start = max(0, total_size - suffix_len)
                        end = total_size - 1
                elif raw_start.isdigit() and (not raw_end or raw_end.isdigit()):
                    start = int(raw_start)
                    end = min(int(raw_end), total_size - 1) if raw_end else total_size - 1
                    if start >= total_size or start > end:
                        valid = False
                else:
                    valid = False
                if not valid:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        content_length = max(0, end - start + 1) if total_size > 0 else 0
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
        if filename:
            ascii_fallback = re.sub(r"[^A-Za-z0-9_.-]+", "_", filename).strip("._") or "download.bin"
            encoded = urllib.parse.quote(filename, safe="")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}',
            )
        for keyword, value in (extra_headers or {}).items():
            self.send_header(keyword, value)
        self.end_headers()

        if content_length <= 0:
            return
        remaining = content_length
        try:
            with target.open("rb") as stream:
                if start:
                    stream.seek(start)
                while remaining > 0:
                    chunk = stream.read(min(chunk_size, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _log_json_response(self, data: Any, status: int) -> None:
        path = urllib.parse.urlsplit(getattr(self, "path", "")).path or "/"
        diagnostics = _response_diagnostics(data)
        if status >= 400:
            log_method = response_logger.error if status >= 500 else response_logger.warning
            log_method(
                "HTTP JSON failure path=%s status=%s ok=%s error_code=%s "
                "error_stage=%s retryable=%s",
                path,
                status,
                diagnostics["ok"],
                diagnostics["error_code"] or "-",
                diagnostics["error_stage"] or "-",
                diagnostics["retryable"],
            )
            response_logger.debug(
                "HTTP JSON failure detail path=%s status=%s error_code=%s message=%s",
                path,
                status,
                diagnostics["error_code"] or "-",
                diagnostics["message"] or "-",
            )
        else:
            response_logger.debug(
                "HTTP JSON response path=%s status=%s ok=%s",
                path,
                status,
                diagnostics["ok"],
            )

    def send_json_with_keepalive(
        self,
        compute: Callable[[], tuple[Any, int]],
        *,
        keepalive_interval: float = 15.0,
    ) -> None:
        """为耗时交互请求（如人工浏览器登录）发送 JSON 前导空白心跳，防止网关空闲超时（如 Cloudflare 524）。

        若 compute 在首个 keepalive_interval 内完成，直接走普通 send_json 保留原始状态码和 Content-Length；
        若超过首个间隔仍在进行，则先发送 HTTP 200 JSON 响应头，定期写入合法 JSON 空白，完成后写入最终载荷。
        """

        done = threading.Event()
        outcome: dict[str, Any] = {}
        ctx = contextvars.copy_context()

        def worker() -> None:
            try:
                outcome["result"] = ctx.run(compute)
            except BaseException as exc:
                outcome["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        interval = max(0.01, float(keepalive_interval))
        if done.wait(timeout=interval):
            if "error" in outcome:
                raise outcome["error"]
            payload, status = outcome["result"]
            self.send_json(payload, status)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        client_alive = True
        while not done.is_set():
            try:
                self.wfile.write(b" \n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                client_alive = False
                break
            done.wait(timeout=interval)

        if not client_alive:
            return
        if "error" in outcome:
            payload = {"ok": False, "error": str(outcome["error"])}
            status = 500
        else:
            payload, status = outcome["result"]
        self._log_json_response(payload, status)
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def send_ndjson(self, items: list[dict[str, Any]], status: int = 200) -> None:
        raw = "".join(
            json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
            for item in items
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_sse_headers(
        self,
        headers: dict[str, str],
        status: int = 200,
    ) -> None:
        """开始一个 Server-Sent Events 响应；头部由调用方提供，不设置 Content-Length。"""

        self.send_response(status)
        for keyword, value in headers.items():
            self.send_header(keyword, value)
        self.end_headers()

    _SSE_SESSION_CHECK_INTERVAL = 15.0

    def write_sse_chunk(self, chunk: bytes) -> None:
        """逐块写 SSE 并立即 flush，保证增量实时送达。"""

        session = getattr(self, "account_session", None)
        if session is not None:
            now_mono = time.monotonic()
            store = self.server.account_runtime.store
            revocation_epoch = getattr(store, "session_revocation_epoch", None)
            last_checked = getattr(self, "_sse_session_checked_at", None)
            last_epoch = getattr(self, "_sse_session_revocation_epoch", None)
            expired = getattr(session, "expires_at", float("inf")) <= time.time()
            needs_check = (
                expired
                or last_checked is None
                or revocation_epoch is None
                or revocation_epoch != last_epoch
                or (now_mono - last_checked) >= self._SSE_SESSION_CHECK_INTERVAL
            )
            if needs_check:
                if expired or not store.session_valid(session.token_hash):
                    raise BrokenPipeError("登录会话已失效，结束事件流。")
                self._sse_session_checked_at = now_mono
                self._sse_session_revocation_epoch = revocation_epoch
        self.wfile.write(chunk)
        self.wfile.flush()

    def read_body(self) -> dict[str, Any]:
        return safe_json_body(self)

    def read_binary_body(
        self,
        *,
        allowed_content_types: frozenset[str],
        max_bytes: int | None = None,
    ) -> bytes:
        return safe_binary_body(
            self,
            allowed_content_types=allowed_content_types,
            max_bytes=max_bytes,
        )

    def _dispatch_business_request(self, dispatch, *, activity="业务请求") -> None:
        with release_guard.admit(activity) as allowed:
            if allowed:
                dispatch(self)
            else:
                self.send_json({"ok": False, "error_code": "RELEASE_DRAINING",
                                "error": "系统正在升级，请稍后再提交。"}, 503)

    def do_GET(self) -> None:
        with authenticated_request(self, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
            if allowed:
                if urllib.parse.urlsplit(self.path).path in CALLBACK_GET_PATHS:
                    self._dispatch_business_request(http_routes.handle_get)
                else:
                    http_routes.handle_get(self)

    def do_POST(self) -> None:
        self.request_started = time.time()
        with authenticated_request(self, public_pages=http_routes.FRONTEND_PAGE_ROUTES) as allowed:
            if allowed:
                path = urllib.parse.urlsplit(self.path).path
                client = self.headers.get("X-Champion-Client")
                if client and (path == "/api/desktop/connect" or
                               path not in _DRAIN_ALLOWED_POST_PATHS | _CONFIRMATION_READS):
                    try:
                        floor = minimum_update(client)
                    except ValueError:
                        self.send_json({"ok": False, "error": "桌面版本标识无效。"}, 400)
                        return
                    except (OSError, KeyError, RuntimeError, TypeError):
                        self.send_json({"ok": False, "error": "桌面版本策略暂时不可用。"}, 503)
                        return
                    if floor:
                        self.send_json({"ok": False, "error_code": "DESKTOP_UPDATE_REQUIRED",
                                        "error": f"请升级到 {floor} 或更高版本后继续。"}, 426)
                        return
                if path in _DRAIN_ALLOWED_POST_PATHS:
                    http_routes.handle_post(self)
                else:
                    activity = None if path in _CONFIRMATION_READS else "业务请求"
                    self._dispatch_business_request(http_routes.handle_post, activity=activity)
