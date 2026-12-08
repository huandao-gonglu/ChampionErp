"""Gemini Canvas 浏览器图片通道；仅使用页面原生注入的模型转发能力。"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context
from datetime import datetime, timezone
from io import BytesIO
import json
import logging
import re
import time
from threading import Condition, Lock
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from PIL import Image

from . import browser_ai_runtime, embedded_browser, gemini_browser_session
from erp_shared.adaptive_concurrency import AdaptiveAccountPool
from erp_shared.browser_ai import (
    CANVAS_PREVIEW_WAIT_SECONDS,
    DEFAULT_GEMINI_CANVAS_IMAGE_MODEL,
    DEFAULT_GEMINI_CANVAS_THINKING_LEVEL,
    canvas_model_supports_thinking_level,
    is_canvas_model,
    normalize_canvas_max_concurrency,
    normalize_canvas_thinking_level,
    normalize_canvas_url,
)
from erp_shared.desktop import LocalImageEditRequest as AiImageEditRequest
from erp_shared.image_trace import normalize_image_aspect_ratio, normalize_image_trace
from pathlib import Path
CAPABILITY_IMAGE_EDIT = "image_edit"
from .embedded_browser import is_browser_bound, is_navigation_error
from .operation import check_cancellation


DEFAULT_IMAGE_MODEL = DEFAULT_GEMINI_CANVAS_IMAGE_MODEL
DEFAULT_CANVAS_PROFILE = "canvas"
DEFAULT_CANVAS_MAX_OUTPUT_TOKENS = 32768
DEFAULT_CANVAS_RESPONSE_MODALITIES = ("IMAGE",)
EMPTY_IMAGE_RETRY_FINISH_REASONS = frozenset({"MAX_TOKENS", "STOP"})
EMPTY_IMAGE_RETRY_SETTLE_SECONDS = 1.0
MAX_IMAGE_BYTES = 20 * 1024 * 1024
PREVIEW_REVEAL_SECONDS = 15
MULTI_ACCOUNT_WARMUP_PREVIEW_SECONDS = 45.0
MULTI_ACCOUNT_WARMUP_RETRY_SETTLE_SECONDS = 1.0
CONSENT_RECLICK_INTERVAL_SECONDS = 5.0
_UNAVAILABLE_ACCOUNT_STATUSES = frozenset({"signed_out", "login_required", "restricted"})
logger = logging.getLogger(__name__)
# 单账号保守天花板（不越界探测以免触发 Google 风控），横向随已启用健康账号数自动扩容，总护栏 8 路。
SINGLE_ACCOUNT_MAX_CONCURRENCY = 2
MAX_TOTAL_CONCURRENCY = 8
CANVAS_RATE_BACKOFF_STEPS = (30.0, 90.0, 300.0)
CANVAS_AIMD_INCREASE_STEP = 0.25
CANVAS_AIMD_INCREASE_INTERVAL = 30.0
CONNECTION_CHECK_CACHE_TTL_SECONDS = 45.0
AUTH_RETRY_SETTLE_SECONDS = 1.5
_profile_init_locks: dict[str, Lock] = {}
_profile_inflight: dict[str, int] = {}
_exclusive_profiles: set[str] = set()
_profile_claims: dict[str, int] = {}
_cooldown_until: dict[str, float] = {}
_rate_pool = AdaptiveAccountPool(
    per_account_ceiling=SINGLE_ACCOUNT_MAX_CONCURRENCY,
    backoff_steps=CANVAS_RATE_BACKOFF_STEPS,
    decrease_factor=0.5,
    min_scale=0.5,
    increase_step=CANVAS_AIMD_INCREASE_STEP,
    increase_interval=CANVAS_AIMD_INCREASE_INTERVAL,
)
_active_generation_request: ContextVar[str] = ContextVar("canvas_generation_request_id", default="")
_warm_contexts: dict[tuple[str, str, str], tuple[str, str, int]] = {}
_last_synced_status: dict[str, tuple[str, str, str, str]] = {}
_check_cache: dict[tuple[str, str, tuple[str, ...]], tuple[float, int, int]] = {}
_inflight_profiles: set[str] = set()
_active_owner_hash = ""
_rr_cursor = 0
_locks_guard = Lock()
_profile_condition = Condition(_locks_guard)

# 只处理当前已配置的 Gemini 共享应用确认框，兼容中英文提示，按钮限定在匹配的可见弹窗内。
_SHARED_APP_CONTINUE_SCRIPT = r"""(expected => {
    if (location.origin !== 'https://gemini.google.com' ||
        location.origin + location.pathname !== expected) return false;
    const visible = element => element.checkVisibility({opacityProperty: true, visibilityProperty: true});
    const text = element => (element.textContent || '').replace(/\s+/g, ' ').trim();
    const isSharedAppDialog = dialog => {
        const content = text(dialog);
        const lower = content.toLowerCase();
        const zhMatch = (content.includes('此应用是由其他用户创建的') && content.includes('不要公开个人信息'))
            || (content.includes('应用可能不安全') && content.includes('不要公开个人信息'));
        const enMatch = (lower.includes('created by another user') || lower.includes('may not be safe') || lower.includes('shared app'))
            && (lower.includes('personal information') || lower.includes('continue'));
        return visible(dialog) && (zhMatch || enMatch);
    };
    const dialogs = [...document.querySelectorAll('dialog,[role="dialog"],[aria-modal="true"]')].filter(isSharedAppDialog);
    if (dialogs.length !== 1) return false;
    const allowedButtons = new Set(['继续', 'continue', 'proceed', 'open', '打开']);
    const buttons = [...dialogs[0].querySelectorAll('button,[role="button"]')]
        .filter(button => allowedButtons.has(text(button).toLowerCase()) && visible(button) &&
            !button.closest('[inert],[aria-disabled="true"],:disabled'));
    if (buttons.length !== 1) return false;
    buttons[0].click();
    return true;
})"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_profile(model: dict[str, Any]) -> str:
    return str(model.get("browser_profile") or "").strip() or DEFAULT_CANVAS_PROFILE


def _reset_owner_state_if_changed(owner_hash: Any) -> None:
    """桌面端切换 ERP 账号后清理上一个账号遗留在常驻执行器中的限流与热页状态。"""
    global _active_owner_hash, _rr_cursor
    normalized = str(owner_hash or "").strip()
    if not normalized:
        return
    with _profile_condition:
        if _active_owner_hash and _active_owner_hash != normalized:
            _cooldown_until.clear()
            _rate_pool.clear_all()
            _warm_contexts.clear()
            _last_synced_status.clear()
            _check_cache.clear()
            _rr_cursor = 0
            _profile_condition.notify_all()
        _active_owner_hash = normalized


def _decorate_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = time.monotonic()
    result = []
    with _locks_guard:
        profiles = [str(item.get("profile") or item.get("id") or "") for item in (accounts or [])]
        cooldowns = {
            profile: _profile_cooldown_until_unlocked(profile, now)
            for profile in profiles
            if profile
        }
        busy_profiles = {
            profile
            for profile in profiles
            if profile and (
                _profile_inflight.get(profile, 0) > 0
                or profile in _exclusive_profiles
                or profile in _inflight_profiles
                or _profile_claims.get(profile, 0) > 0
            )
        }
    for item in accounts or []:
        row = dict(item)
        profile = str(row.get("profile") or row.get("id") or "")
        until = cooldowns.get(profile, 0.0)
        if until > now:
            row["status"] = "rate_limited"
            row["cooldown_seconds"] = max(1, int(until - now))
        else:
            row["cooldown_seconds"] = 0
            if row.get("status") == "rate_limited":
                row["status"] = "signed_in"
                row["last_error"] = ""
        if "busy" in row or profile in busy_profiles:
            row["busy"] = bool(row.get("busy")) or profile in busy_profiles
        result.append(row)
    return result


def list_canvas_accounts() -> list[dict[str, Any]]:
    if not is_browser_bound():
        return []
    response = embedded_browser.request("canvas_accounts_list", timeout=10)
    if isinstance(response, dict):
        _reset_owner_state_if_changed(response.get("owner_hash"))
    accounts = response.get("accounts") if isinstance(response, dict) else []
    return _decorate_accounts(accounts if isinstance(accounts, list) else [])


def _sync_external_cooldown_clear_unlocked(profile: str, now: float) -> None:
    if profile not in _cooldown_until and _rate_pool.is_cooling(profile, now):
        _rate_pool.clear_cooldown(profile)


def _profile_cooldown_until_unlocked(profile: str, now: float) -> float:
    _sync_external_cooldown_clear_unlocked(profile, now)
    pool_until = _rate_pool.cooldown_until(profile, now)
    ext_until = _cooldown_until.get(profile, 0.0)
    effective = max(pool_until, ext_until)
    if effective <= now:
        _cooldown_until.pop(profile, None)
        return 0.0
    return effective


def _profile_concurrency_limit_unlocked(profile: str, now: float | None = None) -> int:
    current = time.monotonic() if now is None else now
    _sync_external_cooldown_clear_unlocked(profile, current)
    if _cooldown_until.get(profile, 0.0) > current:
        return 0
    return _rate_pool.effective_limit(profile, current, ceiling=SINGLE_ACCOUNT_MAX_CONCURRENCY)


def _profile_concurrency_limit(profile: str, now: float | None = None) -> int:
    with _locks_guard:
        return _profile_concurrency_limit_unlocked(profile, now)


def _claim_profile(profile: str) -> None:
    if not profile:
        return
    with _locks_guard:
        if profile not in _inflight_profiles:
            _profile_claims[profile] = 0
        _profile_claims[profile] = _profile_claims.get(profile, 0) + 1
        _inflight_profiles.add(profile)


def _release_profile_claim(profile: str) -> None:
    if not profile:
        return
    with _locks_guard:
        remaining = _profile_claims.get(profile, 0) - 1
        if remaining > 0:
            _profile_claims[profile] = remaining
        else:
            _profile_claims.pop(profile, None)
            _inflight_profiles.discard(profile)
        _profile_condition.notify_all()


def _invalidate_warm_profile(profile: str, *, page_id: str = "") -> None:
    if not profile:
        return
    with _locks_guard:
        for key in [k for k in _warm_contexts if k[1] == profile]:
            cached = _warm_contexts.get(key)
            if page_id and cached is not None and cached[0] != page_id:
                continue
            _warm_contexts.pop(key, None)
        _check_cache.clear()


def _sync_account_status(
    profile: str,
    *,
    email: str = "",
    name: str = "",
    status: str = "signed_in",
    last_error: str = "",
    only_if_exists: bool = False,
    force: bool = False,
) -> dict[str, Any] | None:
    if not is_browser_bound() or not profile:
        return None
    normalized_err = str(last_error or "")[:500]
    signature = (email, name, status, normalized_err)
    if not force and status == "signed_in":
        with _locks_guard:
            previous = _last_synced_status.get(profile)
            if previous is not None and previous[2] == "signed_in" and previous[3] == "" and (
                (not email or previous[0] == email) and (not name or previous[1] == name)
            ):
                return None
    try:
        payload: dict[str, Any] = {
            "profile": profile,
            "status": status,
            "last_checked_at": _utc_now(),
            "last_error": normalized_err,
        }
        if only_if_exists:
            payload["only_if_exists"] = True
        if email:
            payload["email"] = email
        if name:
            payload["name"] = name
        result = embedded_browser.request("canvas_account_upsert", timeout=10, **payload)
        if isinstance(result, dict):
            _reset_owner_state_if_changed(result.get("owner_hash"))
            for removed in result.get("removed_profiles") or []:
                removed_profile = str(removed or "").strip()
                if removed_profile and removed_profile != profile:
                    _clear_rate_limit(removed_profile, clear_throttle=True)
                    _invalidate_warm_profile(removed_profile)
                    with _locks_guard:
                        _last_synced_status.pop(removed_profile, None)
        if not (only_if_exists and isinstance(result, dict) and "account" in result and result["account"] is None):
            with _locks_guard:
                _last_synced_status[profile] = signature
        return result
    except Exception:
        return None


def _mark_rate_limited(
    profile: str,
    error_text: str,
    *,
    request_id: str = "",
    sent_at: float | None = None,
) -> None:
    now = time.monotonic()
    with _locks_guard:
        _sync_external_cooldown_clear_unlocked(profile, now)
        cd = _rate_pool.record_rate_limit(
            profile,
            request_id=request_id or uuid4().hex,
            sent_at=now if sent_at is None else sent_at,
            now=now,
        )
        _cooldown_until[profile] = cd.until
        _check_cache.clear()
        _profile_condition.notify_all()
    _sync_account_status(profile, status="rate_limited", last_error=error_text, only_if_exists=True, force=True)


def _record_profile_success(profile: str, *, request_id: str = "") -> None:
    now = time.monotonic()
    with _locks_guard:
        _sync_external_cooldown_clear_unlocked(profile, now)
        prev_limit = _rate_pool.effective_limit(profile, now, ceiling=SINGLE_ACCOUNT_MAX_CONCURRENCY)
        was_half_open = _rate_pool.is_half_open(profile, now)
        _rate_pool.record_success(profile, request_id=request_id, now=now)
        if not _rate_pool.is_cooling(profile, now):
            _cooldown_until.pop(profile, None)
        next_limit = _rate_pool.effective_limit(profile, now, ceiling=SINGLE_ACCOUNT_MAX_CONCURRENCY)
        if was_half_open or next_limit != prev_limit:
            _check_cache.clear()
        _profile_condition.notify_all()


def _clear_rate_limit(profile: str, *, clear_throttle: bool = False) -> None:
    with _locks_guard:
        _cooldown_until.pop(profile, None)
        if clear_throttle:
            _rate_pool.reset_account(profile)
            _check_cache.clear()
        else:
            _rate_pool.clear_cooldown(profile)
        _profile_condition.notify_all()


def _canvas_url(model: dict[str, Any]) -> str:
    return normalize_canvas_url(browser_ai_runtime.browser_ai_url(model))


def _evaluate(cdp, expression: str, *, session_id: str = "", context_id: int | None = None,
              timeout: float = 20) -> Any:
    params: dict[str, Any] = {"expression": expression, "returnByValue": True, "awaitPromise": True}
    if context_id is not None:
        params["contextId"] = context_id
    result = cdp.call("Runtime.evaluate", params, timeout=timeout, session_id=session_id)
    if result.get("exceptionDetails"):
        raise RuntimeError("Canvas 页面执行失败，请检查页面是否仍已登录并保持打开。")
    return result.get("result", {}).get("value")


class CanvasPreparationError(RuntimeError):
    code = "CANVAS_REQUEST_NOT_SENT"
    outcome_unknown = False


def _canvas_context(
    cdp,
    timeout: float = CANVAS_PREVIEW_WAIT_SECONDS,
    *,
    expected_url: str = "",
    allow_reveal: bool = True,
) -> tuple[str, int]:
    """从当前标签关联的 iframe 中选择原生执行环境，禁止使用隔离世界替代。"""
    sessions: list[str] = []
    contexts: list[tuple[str, dict[str, Any]]] = []

    def receive(event: dict[str, Any]) -> None:
        params = event.get("params") or {}
        if event.get("method") == "Target.attachedToTarget":
            if (params.get("targetInfo") or {}).get("type") == "iframe":
                sessions.append(params["sessionId"])
        elif event.get("method") == "Runtime.executionContextCreated":
            context = params.get("context") or {}
            origin = urlsplit(str(context.get("origin") or ""))
            if (
                (context.get("auxData") or {}).get("isDefault")
                and origin.scheme == "https"
                and (origin.hostname or "").endswith(".scf.usercontent.goog")
            ):
                contexts.append((event.get("sessionId", ""), context))

    cdp.call("Target.setAutoAttach", {
        "autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True,
        "filter": [{"type": "iframe"}, {"exclude": True}],
    }, on_event=receive)
    cdp.call("Runtime.enable", on_event=receive)
    enabled_sessions: set[str] = set()
    start = time.monotonic()
    deadline = start + max(0, timeout)
    shown_reason = ""
    # 热复用页面已通过共享弹窗确认，跳过重跑确认脚本以减少往返；
    # 若冷启动首次点击发生在弹窗事件尚未绑定时，间隔数秒且仍无 iframe 时补点一次。
    reused_warm = bool(getattr(cdp, "reused_warm", False))
    consent_clicked = reused_warm
    consent_clicked_at = 0.0
    while True:
        check_cancellation()
        now_loop = time.monotonic()
        should_check_consent = bool(expected_url) and not reused_warm and (
            not consent_clicked
            or (not contexts and now_loop - consent_clicked_at >= CONSENT_RECLICK_INTERVAL_SECONDS)
        )
        if should_check_consent:
            try:
                clicked = _evaluate(
                    cdp, f"{_SHARED_APP_CONTINUE_SCRIPT}({json.dumps(expected_url)})",
                ) is True
                if clicked:
                    consent_clicked = True
                    consent_clicked_at = time.monotonic()
                elif consent_clicked:
                    consent_clicked_at = time.monotonic()
            except RuntimeError as exc:
                if not is_navigation_error(exc):
                    raise
        for session in dict.fromkeys(sessions):
            if session not in enabled_sessions:
                cdp.call("Runtime.enable", session_id=session, on_event=receive)
                enabled_sessions.add(session)
        for session, context in contexts.copy():
            try:
                ready = _evaluate(cdp, """(() => Boolean(
                    document.querySelector('script[data-bard-client-injected="true"]') &&
                    Function.prototype.toString.call(window.fetch).includes('requestFetch')
                ))()""", session_id=session, context_id=context["id"])
            except RuntimeError as exc:
                if not is_navigation_error(exc):
                    raise
                contexts.remove((session, context))
                continue
            if ready:
                if shown_reason:
                    cdp.hide()
                return session, context["id"]
        if time.monotonic() >= deadline:
            break
        if allow_reveal and time.monotonic() - start >= PREVIEW_REVEAL_SECONDS:
            reason = "CANVAS_CONNECTION" if contexts else "CANVAS_PREVIEW"
            if reason != shown_reason:
                cdp.show(reason)
                shown_reason = reason
        # 新启动的页面可能先完成主文档，再加载 Canvas；只等待通道，不发送模型请求。
        cdp.call("Page.getFrameTree", on_event=receive)
        time.sleep(0.25)
    if contexts:
        raise CanvasPreparationError("已检测到 Canvas 预览，但翻译连接未就绪。")
    raise CanvasPreparationError("未检测到 Canvas 应用预览。重试时请在 ERP 弹出的 Gemini 窗口中打开预览。")


def _verify_page(cdp, wanted):
    actual = urlsplit(str(_evaluate(cdp, "location.href")))
    if (actual.scheme, actual.netloc, actual.path) != (wanted.scheme, wanted.netloc, wanted.path):
        raise CanvasPreparationError("当前 Gemini 页面与模型配置的 Canvas 地址不一致。")


def _probe_canvas_ready(cdp, session_id: str, context_id: int) -> bool:
    try:
        return bool(_evaluate(
            cdp,
            """(() => Boolean(
                document.querySelector('script[data-bard-client-injected="true"]') &&
                Function.prototype.toString.call(window.fetch).includes('requestFetch')
            ))()""",
            session_id=session_id,
            context_id=context_id,
            timeout=8,
        ))
    except Exception:
        return False


def _detach_page_debugger(cdp) -> bool:
    page_id = str(getattr(cdp, "id", "") or "")
    if not is_browser_bound() or not page_id:
        return True
    try:
        return bool(embedded_browser.request("detach_debugger", page=page_id, timeout=10))
    except Exception:
        return False


def _acquire_profile_slot(
    profile: str,
    deadline: float,
    *,
    exclusive: bool,
    generation_request_id: str = "",
) -> None:
    with _profile_condition:
        while True:
            check_cancellation()
            now = time.monotonic()
            inflight = _profile_inflight.get(profile, 0)
            if exclusive:
                can_enter = inflight == 0 and profile not in _exclusive_profiles
                wait_cap = 0.5
            elif generation_request_id:
                cooldown_until = _profile_cooldown_until_unlocked(profile, now)
                if cooldown_until > now:
                    can_enter = False
                    wait_cap = min(0.5, cooldown_until - now)
                else:
                    limit = max(1, _profile_concurrency_limit_unlocked(profile, now))
                    can_enter = (
                        profile not in _exclusive_profiles
                        and inflight < limit
                        and _rate_pool.try_claim_probe(profile, generation_request_id, now)
                    )
                    wait_cap = 0.5
            else:
                limit = max(1, _profile_concurrency_limit_unlocked(profile, now))
                can_enter = profile not in _exclusive_profiles and inflight < limit
                wait_cap = 0.5
            if can_enter:
                _profile_inflight[profile] = inflight + 1
                if exclusive:
                    _exclusive_profiles.add(profile)
                return
            remaining = deadline - now
            if remaining <= 0:
                raise gemini_browser_session.CanvasPreparationTimeout("Gemini 浏览器正在处理其他图片，本次尚未发送。")
            _profile_condition.wait(timeout=min(wait_cap, remaining))


def _release_profile_slot(
    profile: str,
    *,
    exclusive: bool,
    generation_request_id: str = "",
) -> None:
    with _profile_condition:
        remaining = _profile_inflight.get(profile, 0) - 1
        if remaining > 0:
            _profile_inflight[profile] = remaining
        else:
            _profile_inflight.pop(profile, None)
        if exclusive:
            _exclusive_profiles.discard(profile)
        if generation_request_id:
            _rate_pool.release_probe(profile, generation_request_id)
        _profile_condition.notify_all()


def _acquire_init_lock(profile: str, deadline: float) -> Lock:
    with _locks_guard:
        init_lock = _profile_init_locks.setdefault(profile, Lock())
    while not init_lock.acquire(timeout=0.5):
        check_cancellation()
        if time.monotonic() >= deadline:
            raise gemini_browser_session.CanvasPreparationTimeout("Gemini 浏览器正在准备会话，本次尚未发送。")
    return init_lock


def _open_and_prepare(
    app_dir,
    model,
    expected,
    expected_url: str,
    profile: str,
    app_key: str,
    timeout: int,
    *,
    force_login: bool,
    allow_interactive: bool,
    use_warm: bool,
    preview_timeout: float | None = None,
) -> tuple[ExitStack, Any, str, int]:
    attempt_stack = ExitStack()
    cdp = None

    def _discover_context(target_cdp) -> tuple[str, int]:
        ctx_kwargs: dict[str, Any] = {"expected_url": expected_url}
        if not allow_interactive:
            ctx_kwargs["allow_reveal"] = False
        if preview_timeout is not None:
            return _canvas_context(target_cdp, timeout=preview_timeout, **ctx_kwargs)
        return _canvas_context(target_cdp, **ctx_kwargs)

    try:
        warm_entry = None
        if use_warm and not force_login:
            with _locks_guard:
                warm_entry = _warm_contexts.get((app_key, profile, expected_url))
        connect_kwargs: dict[str, Any] = {
            "force_login": force_login,
            "allow_interactive": allow_interactive,
        }
        if warm_entry:
            connect_kwargs["warm_page_id"] = warm_entry[0]
        cdp = attempt_stack.enter_context(gemini_browser_session.connect_gemini_page(
            app_dir, model, min(timeout, 45), **connect_kwargs,
        ))
        reused_warm = bool(getattr(cdp, "reused_warm", False))
        page_id = str(getattr(cdp, "id", "") or "")
        _verify_page(cdp, expected)
        if reused_warm and warm_entry and warm_entry[0] == page_id:
            cached_session, cached_context = warm_entry[1], warm_entry[2]
            if _probe_canvas_ready(cdp, cached_session, cached_context):
                return attempt_stack, cdp, cached_session, cached_context
            # 缓存上下文失效：仅本调用持有时卸载调试器重探；有其他并发调用在飞时标记退场并新开页面。
            if not _detach_page_debugger(cdp):
                return attempt_stack, cdp, "", -1
            session, context = _discover_context(cdp)
            return attempt_stack, cdp, session, context
        session, context = _discover_context(cdp)
        if not reused_warm:
            # 人工展开预览时可能导航到其他分享页；提交前再次核对归属。
            _verify_page(cdp, expected)
        return attempt_stack, cdp, session, context
    except BaseException:
        if cdp is not None:
            cdp.reusable = False
            if not allow_interactive and hasattr(cdp, "close_on_exit"):
                cdp.close_on_exit = True
        attempt_stack.close()
        raise


@contextmanager
def _connection(
    app_dir,
    model,
    timeout,
    force_login=False,
    *,
    allow_interactive: bool = True,
    preview_timeout: float | None = None,
    use_warm: bool = True,
):
    check_cancellation()
    expected = urlsplit(_canvas_url(model))
    expected_url = f"{expected.scheme}://{expected.netloc}{expected.path}"
    profile = _resolve_profile(model)
    app_key = str(app_dir or "")
    exclusive = bool(force_login)
    generation_request_id = "" if exclusive else _active_generation_request.get()
    deadline = time.monotonic() + max(1, timeout) + gemini_browser_session.LOGIN_WAIT_SECONDS
    _acquire_profile_slot(
        profile,
        deadline,
        exclusive=exclusive,
        generation_request_id=generation_request_id,
    )
    try:
        check_cancellation()
        with ExitStack() as stack:
            cdp = None
            page_id = ""
            # 初始化锁仅覆盖页面打开、登录校验与 iframe 通道探测；进入模型 fetch 前即释放以允许同账号并发。
            init_lock = _acquire_init_lock(profile, deadline)
            try:
                check_cancellation()
                attempt_stack, cdp, session, context = _open_and_prepare(
                    app_dir, model, expected, expected_url, profile, app_key, timeout,
                    force_login=force_login, allow_interactive=allow_interactive,
                    use_warm=use_warm, preview_timeout=preview_timeout,
                )
                if context == -1:
                    stale_page_id = str(getattr(cdp, "id", "") or "")
                    _invalidate_warm_profile(profile, page_id=stale_page_id)
                    if cdp is not None:
                        cdp.reusable = False
                        if hasattr(cdp, "close_on_exit"):
                            cdp.close_on_exit = True
                    attempt_stack.close()
                    attempt_stack, cdp, session, context = _open_and_prepare(
                        app_dir, model, expected, expected_url, profile, app_key, timeout,
                        force_login=force_login, allow_interactive=allow_interactive,
                        use_warm=False, preview_timeout=preview_timeout,
                    )
                stack.push(attempt_stack.pop_all())
                page_id = str(getattr(cdp, "id", "") or "")
                if page_id:
                    with _locks_guard:
                        _warm_contexts[(app_key, profile, expected_url)] = (page_id, session, context)
            except (
                CanvasPreparationError,
                gemini_browser_session.CanvasPreparationTimeout,
                gemini_browser_session.CanvasLoginRequired,
                gemini_browser_session.CanvasAccountRestricted,
            ):
                _invalidate_warm_profile(profile, page_id=str(getattr(cdp, "id", "") or ""))
                raise
            except Exception as exc:
                _invalidate_warm_profile(profile, page_id=str(getattr(cdp, "id", "") or ""))
                check_cancellation()
                raise CanvasPreparationError(f"Canvas 准备失败，图片尚未发送。{exc}") from exc
            finally:
                init_lock.release()
            _sync_account_status(
                profile,
                email=getattr(cdp, "account_email", ""),
                name=getattr(cdp, "account_name", ""),
                status="signed_in",
                last_error="",
            )
            yield cdp, session, context
            if not getattr(cdp, "reusable", True):
                _invalidate_warm_profile(profile, page_id=page_id)
    finally:
        _release_profile_slot(
            profile,
            exclusive=exclusive,
            generation_request_id=generation_request_id,
        )


def _profile_load_key_unlocked(profile: str, now: float) -> tuple[int, int, int, int]:
    active_slots = _profile_inflight.get(profile, 0)
    claimed = _profile_claims.get(profile, 0) if profile in _inflight_profiles else 0
    load = max(active_slots, claimed, 1 if profile in _inflight_profiles else 0)
    cooldown_until = _profile_cooldown_until_unlocked(profile, now)
    limit = max(1, _profile_concurrency_limit_unlocked(profile, now))
    probe_busy = 1 if _rate_pool.is_probe_inflight(profile, now) else 0
    half_open = 1 if _rate_pool.is_half_open(profile, now) else 0
    saturated = 1 if (cooldown_until > now or profile in _exclusive_profiles or probe_busy or load >= limit) else 0
    return (saturated, probe_busy, load, half_open)


def _claim_next_candidate_profile(candidates: list[str], deadline: float) -> str:
    """按任意空闲健康账号领槽；全员饱和时在条件变量上统一等待，避免提前钉死单个账号引发跨账号队头阻塞。"""
    if not candidates:
        raise CanvasPreparationError("未找到可用的 Google 账号。")
    with _profile_condition:
        while True:
            check_cancellation()
            now = time.monotonic()
            ordered = sorted(candidates, key=lambda profile: _profile_load_key_unlocked(profile, now))
            chosen = ordered[0]
            if _profile_load_key_unlocked(chosen, now)[0] == 0:
                if chosen not in _inflight_profiles:
                    _profile_claims[chosen] = 0
                _profile_claims[chosen] = _profile_claims.get(chosen, 0) + 1
                _inflight_profiles.add(chosen)
                return chosen
            remaining = deadline - now
            if remaining <= 0:
                raise gemini_browser_session.CanvasPreparationTimeout("Gemini 浏览器正在处理其他图片，本次尚未发送。")
            cooldowns = [
                until - now
                for profile in candidates
                if (until := _profile_cooldown_until_unlocked(profile, now)) > now
            ]
            wait_cap = min(0.5, min(cooldowns)) if len(cooldowns) == len(candidates) else 0.5
            _profile_condition.wait(timeout=min(max(0.01, wait_cap), remaining))


def _select_candidate_profiles(model: dict[str, Any], *, claim_first: bool = False) -> list[str]:
    global _rr_cursor
    fallback = [_resolve_profile(model)]
    if not is_browser_bound():
        if claim_first:
            _claim_profile(fallback[0])
        return fallback
    accounts = list_canvas_accounts()
    if not accounts:
        if claim_first:
            _claim_profile(fallback[0])
        return fallback
    enabled = [item for item in accounts if item.get("enabled", True)]
    if not enabled:
        raise CanvasPreparationError("所有已登录的 Google 账号均已停用，请在设置中至少启用一个账号。")
    now = time.monotonic()
    with _locks_guard:
        ready = [
            str(item["profile"]) for item in enabled
            if item.get("status") not in _UNAVAILABLE_ACCOUNT_STATUSES
            and _profile_cooldown_until_unlocked(str(item["profile"]), now) <= now
        ]
        if not ready:
            cooling = sorted(
                (str(item["profile"]) for item in enabled if item.get("status") not in _UNAVAILABLE_ACCOUNT_STATUSES),
                key=lambda p: _profile_cooldown_until_unlocked(p, now),
            )
            if not cooling:
                has_restricted = any(item.get("status") == "restricted" for item in enabled)
                if has_restricted and all(item.get("status") == "restricted" for item in enabled):
                    raise CanvasPreparationError("所有已启用的 Google 账号均受 Google 限制无法访问 Gemini，请先解除限制或添加其他账号。")
                if has_restricted:
                    raise CanvasPreparationError("所有已启用的 Google 账号均未登录、登录已过期或受 Google 限制，请前往设置处理。")
                raise CanvasPreparationError("所有已启用的 Google 账号均未登录或登录已过期，请前往设置重新登录。")
            earliest = max(1, int(_profile_cooldown_until_unlocked(cooling[0], now) - now))
            raise RuntimeError(f"所有已启用的 Google 账号均处于限流冷却中（约 {earliest} 秒后恢复），请稍后重试或添加新的 Google 账号。")
        start = _rr_cursor % len(ready)
        _rr_cursor += 1
        rotated = ready[start:] + ready[:start]

        # 横向优先把并发分散到负载最低的健康账号；半开探针账号在同负载时让位于健康账号。
        ordered = sorted(rotated, key=lambda profile: _profile_load_key_unlocked(profile, now))
        if claim_first and ordered:
            chosen = ordered[0]
            if chosen not in _inflight_profiles:
                _profile_claims[chosen] = 0
            _profile_claims[chosen] = _profile_claims.get(chosen, 0) + 1
            _inflight_profiles.add(chosen)
        return ordered


def _configured_max_concurrency_cap(model: dict[str, Any]) -> int:
    try:
        configured = normalize_canvas_max_concurrency(model.get("max_concurrency") if isinstance(model, dict) else None)
    except ValueError:
        configured = None
    if configured is None:
        return MAX_TOTAL_CONCURRENCY
    return max(1, min(MAX_TOTAL_CONCURRENCY, configured))


def check_canvas_connection(app_dir, model, timeout=45, *, force_login: bool = False) -> dict[str, Any]:
    concurrency_cap = _configured_max_concurrency_cap(model)
    if is_browser_bound() and not force_login:
        accounts = list_canvas_accounts()
        if accounts:
            candidates = _select_candidate_profiles(model)
            cache_key = (str(app_dir or ""), _canvas_url(model), tuple(sorted(candidates)))
            now = time.monotonic()
            with _locks_guard:
                cached = _check_cache.get(cache_key)
                if cached and cached[0] > now:
                    return {
                        "ready_accounts": cached[1],
                        "max_concurrency": max(1, min(concurrency_cap, cached[2])),
                    }
            warmup_targets = candidates[:min(MAX_TOTAL_CONCURRENCY, len(candidates))]
            multi_target = len(warmup_targets) > 1
            open_timeout = max(timeout, 45) if multi_target else timeout
            warmup_started = time.monotonic()

            def _warm_one(
                profile: str,
                *,
                allow_interactive: bool,
                retry_on_prep_error: bool = False,
                preview_timeout: float | None = None,
            ) -> str | None:
                effective = {**model, "browser_profile": profile}
                max_attempts = 2 if retry_on_prep_error else 1
                started = time.monotonic()
                for attempt in range(1, max_attempts + 1):
                    try:
                        conn_kwargs: dict[str, Any] = {}
                        if not allow_interactive:
                            conn_kwargs["allow_interactive"] = False
                        if preview_timeout is not None:
                            conn_kwargs["preview_timeout"] = preview_timeout
                        if attempt > 1:
                            conn_kwargs["use_warm"] = False
                        with _connection(app_dir, effective, open_timeout, force_login=False, **conn_kwargs):
                            if attempt > 1:
                                logger.info(
                                    "Canvas 账号 %s 预热重试成功（第 %d/%d 次，总耗时 %.1fs）",
                                    profile, attempt, max_attempts, time.monotonic() - started,
                                )
                            return profile
                    except gemini_browser_session.CanvasAccountRestricted as exc:
                        logger.warning(
                            "Canvas 账号 %s 预检发现被 Google 限制（耗时 %.1fs）：%s",
                            profile, time.monotonic() - started, exc,
                        )
                        _sync_account_status(
                            profile,
                            status="restricted",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        raise
                    except gemini_browser_session.CanvasLoginRequired as exc:
                        logger.warning(
                            "Canvas 账号 %s 预检发现登录已过期（耗时 %.1fs）：%s",
                            profile, time.monotonic() - started, exc,
                        )
                        _sync_account_status(
                            profile,
                            status="login_required",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        raise
                    except (CanvasPreparationError, gemini_browser_session.CanvasPreparationTimeout) as exc:
                        check_cancellation()
                        elapsed = time.monotonic() - started
                        if attempt < max_attempts:
                            logger.warning(
                                "Canvas 账号 %s 预热失败（第 %d/%d 次，耗时 %.1fs），关闭旧页并重开重试：%s",
                                profile, attempt, max_attempts, elapsed, exc,
                            )
                            _invalidate_warm_profile(profile)
                            _sleep_cancellable(MULTI_ACCOUNT_WARMUP_RETRY_SETTLE_SECONDS)
                            continue
                        logger.warning(
                            "Canvas 账号 %s 预热失败（第 %d/%d 次，耗时 %.1fs）：%s",
                            profile, attempt, max_attempts, elapsed, exc,
                        )
                        _sync_account_status(
                            profile,
                            status="signed_in",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Canvas 账号 %s 预热异常（耗时 %.1fs）：%s",
                            profile, time.monotonic() - started, exc,
                        )
                        _sync_account_status(
                            profile,
                            status="signed_in",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        raise
                return None

            ready_profiles: list[str] = []
            login_required_profiles: list[str] = []
            restricted_profiles: list[str] = []
            failed_profiles: list[str] = []
            last_error: Exception | None = None
            if not multi_target:
                try:
                    warmed = _warm_one(warmup_targets[0], allow_interactive=True)
                    if warmed:
                        ready_profiles.append(warmed)
                except gemini_browser_session.CanvasAccountRestricted as exc:
                    restricted_profiles.append(warmup_targets[0])
                    last_error = exc
                except gemini_browser_session.CanvasLoginRequired as exc:
                    login_required_profiles.append(warmup_targets[0])
                    last_error = exc
                except Exception as exc:
                    failed_profiles.append(warmup_targets[0])
                    last_error = exc
            else:
                # 多账号并行预检禁止弹出登录窗，放宽冷启动预览等待并允许关闭重开重试 1 次，
                # 避免单个账号偶发卡满拖慢整批启动或把并发腰斩。
                with ThreadPoolExecutor(max_workers=len(warmup_targets), thread_name_prefix="canvas-warmup") as pool:
                    futures = [
                        (
                            profile,
                            pool.submit(
                                copy_context().run,
                                _warm_one,
                                profile,
                                allow_interactive=False,
                                retry_on_prep_error=True,
                                preview_timeout=MULTI_ACCOUNT_WARMUP_PREVIEW_SECONDS,
                            ),
                        )
                        for profile in warmup_targets
                    ]
                    for profile, future in futures:
                        try:
                            warmed = future.result()
                            if warmed:
                                ready_profiles.append(warmed)
                        except gemini_browser_session.CanvasAccountRestricted as exc:
                            restricted_profiles.append(profile)
                            last_error = exc
                        except gemini_browser_session.CanvasLoginRequired as exc:
                            login_required_profiles.append(profile)
                            last_error = exc
                        except Exception as exc:
                            failed_profiles.append(profile)
                            last_error = exc
                if not ready_profiles and login_required_profiles:
                    check_cancellation()
                    fallback_interactive_profile = login_required_profiles[-1]
                    try:
                        warmed = _warm_one(fallback_interactive_profile, allow_interactive=True)
                        if warmed:
                            ready_profiles.append(warmed)
                            login_required_profiles.remove(fallback_interactive_profile)
                    except Exception as exc:
                        last_error = exc
            if ready_profiles:
                effective_ready = min(MAX_TOTAL_CONCURRENCY, max(1, len(ready_profiles)))
                with _locks_guard:
                    now_after = time.monotonic()
                    total_capacity = sum(max(1, _profile_concurrency_limit_unlocked(p, now_after)) for p in ready_profiles)
                    uncapped_concurrency = min(MAX_TOTAL_CONCURRENCY, max(1, total_capacity))
                    max_concurrency = max(1, min(concurrency_cap, uncapped_concurrency))
                    if not failed_profiles:
                        unavailable_set = set(login_required_profiles) | set(restricted_profiles)
                        active_candidates = tuple(sorted(p for p in candidates if p not in unavailable_set))
                        result_cache_key = (str(app_dir or ""), _canvas_url(model), active_candidates)
                        _check_cache[result_cache_key] = (
                            now_after + CONNECTION_CHECK_CACHE_TTL_SECONDS,
                            effective_ready,
                            uncapped_concurrency,
                        )
                if login_required_profiles or restricted_profiles or failed_profiles:
                    logger.info(
                        "Canvas 预检完成（耗时 %.1fs）：就绪 %d/%d（%s），并发上限 %d，过期 %s，受限 %s，失败 %s",
                        time.monotonic() - warmup_started,
                        len(ready_profiles),
                        len(warmup_targets),
                        ",".join(ready_profiles),
                        max_concurrency,
                        ",".join(login_required_profiles) or "-",
                        ",".join(restricted_profiles) or "-",
                        ",".join(failed_profiles) or "-",
                    )
                return {"ready_accounts": effective_ready, "max_concurrency": max_concurrency}
            if last_error is not None:
                raise last_error
    with _connection(app_dir, model, timeout, force_login=force_login):
        pass
    fallback_profile = _resolve_profile(model)
    with _locks_guard:
        fallback_concurrency = min(concurrency_cap, max(1, _profile_concurrency_limit_unlocked(fallback_profile)))
    return {"ready_accounts": 1, "max_concurrency": fallback_concurrency}


def login_canvas_account(
    app_dir,
    model: dict[str, Any],
    *,
    profile: str = "",
    force_login: bool = False,
    check_only: bool = False,
    timeout: int = 45,
) -> dict[str, Any]:
    target_profile = str(profile or "").strip() or f"acct_{uuid4().hex[:8]}"
    effective_model = {**model, "browser_profile": target_profile}
    try:
        with _connection(
            app_dir, effective_model, timeout,
            force_login=force_login, allow_interactive=not check_only,
        ) as (cdp, _session, _context):
            email = getattr(cdp, "account_email", "")
            name = getattr(cdp, "account_name", "")
        _clear_rate_limit(target_profile, clear_throttle=True)
        saved = _sync_account_status(
            target_profile, email=email, name=name, status="signed_in", last_error="", force=True,
        ) or {}
        with _locks_guard:
            _check_cache.clear()
        accounts = _decorate_accounts(saved.get("accounts") or list_canvas_accounts())
        account = next((item for item in accounts if item.get("profile") == target_profile), saved.get("account") or {
            "id": target_profile, "profile": target_profile, "email": email, "name": name,
            "enabled": True, "status": "signed_in", "last_checked_at": _utc_now(), "last_error": "",
        })
        return {"ok": True, "account": account, "accounts": accounts}
    except gemini_browser_session.CanvasAccountRestricted as exc:
        _sync_account_status(target_profile, status="restricted", last_error=str(exc), only_if_exists=True, force=True)
        return {
            "ok": False,
            "restricted": True,
            "error": str(exc),
            "accounts": list_canvas_accounts(),
        }
    except gemini_browser_session.CanvasLoginRequired as exc:
        _sync_account_status(target_profile, status="login_required", last_error=str(exc), only_if_exists=True, force=True)
        return {
            "ok": False,
            "login_required": True,
            "error": str(exc),
            "accounts": list_canvas_accounts(),
        }
    except (CanvasPreparationError, gemini_browser_session.CanvasPreparationTimeout) as exc:
        if check_only:
            _sync_account_status(target_profile, status="signed_in", last_error=str(exc), only_if_exists=True, force=True)
            return {
                "ok": False,
                "error": str(exc),
                "accounts": list_canvas_accounts(),
            }
        raise


def logout_canvas_account(profile: str) -> dict[str, Any]:
    target = str(profile or "").strip()
    if not target:
        raise ValueError("缺少要取消登录的 Google 账号标识。")
    with _profile_condition:
        busy = (
            _profile_inflight.get(target, 0) > 0
            or target in _exclusive_profiles
            or target in _inflight_profiles
            or _profile_claims.get(target, 0) > 0
        )
        if busy:
            raise RuntimeError("该 Google 账号正在执行修图任务，请等待完成后再取消登录。")
        _exclusive_profiles.add(target)
    try:
        result = embedded_browser.request("canvas_account_logout", timeout=15, profile=target)
        if isinstance(result, dict):
            _reset_owner_state_if_changed(result.get("owner_hash"))
        _clear_rate_limit(target, clear_throttle=True)
        _invalidate_warm_profile(target)
        with _locks_guard:
            _last_synced_status.pop(target, None)
        accounts = result.get("accounts") if isinstance(result, dict) else []
        return {"ok": True, "accounts": _decorate_accounts(accounts)}
    finally:
        with _profile_condition:
            _exclusive_profiles.discard(target)
            _profile_condition.notify_all()


def toggle_canvas_account(profile: str, enabled: bool) -> dict[str, Any]:
    target = str(profile or "").strip()
    if not target:
        raise ValueError("缺少 Google 账号标识。")
    with _locks_guard:
        _check_cache.clear()
    result = embedded_browser.request("canvas_account_set_enabled", timeout=10, profile=target, enabled=bool(enabled))
    if isinstance(result, dict):
        _reset_owner_state_if_changed(result.get("owner_hash"))
    accounts = result.get("accounts") if isinstance(result, dict) else []
    return {"ok": True, "accounts": _decorate_accounts(accounts)}


def _source_part(app_dir, item: dict[str, Any]) -> dict[str, Any]:
    path = None
    for key in ("path", "local_path"):
        candidate = Path(str(item[key])) if item.get(key) else None
        if candidate and candidate.is_file():
            path = candidate
            break
    if path is None:
        raise ValueError("Canvas 修图需要可读取的本地源图片。")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("Canvas 单张源图片不能超过 20 MB。")
    raw = path.read_bytes()
    with Image.open(BytesIO(raw)) as image:
        mime = Image.MIME.get(image.format, "")
        image.verify()
    if mime not in {"image/png", "image/jpeg", "image/webp"}:
        raise ValueError("Canvas 修图仅支持 PNG、JPEG 和 WebP 图片。")
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}}


class CanvasGenerationError(RuntimeError):
    outcome_unknown = False

    def __init__(self, message: str, *, trace: dict[str, Any] | None = None, finish_reason: str = "") -> None:
        super().__init__(message)
        self.trace = dict(trace) if isinstance(trace, dict) else {}
        self.finish_reason = str(finish_reason or "").strip()


def _format_empty_image_error(raw_error: str, finish_reason: str) -> str:
    reason = str(finish_reason or "").strip().upper()
    if reason == "MAX_TOKENS":
        return "Canvas 思考轮次耗尽输出上限，未返回图片（MAX_TOKENS），可重试当前页或切换为标准思考深度。"
    if reason == "STOP" and "Canvas 未返回图片" in raw_error:
        return "Canvas 本次未输出图片（STOP），请重试当前页。"
    return str(raw_error)[:1000]


def _decode_results(
    data: dict[str, Any],
    source_id: str,
    mode: str,
    *,
    count: int = 1,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    normalized_trace = normalize_image_trace(trace if trace is not None else data.get("trace"))
    if data.get("error"):
        finish_reason = str(normalized_trace.get("finish_reason") or "").strip()
        message = _format_empty_image_error(str(data["error"]), finish_reason)
        if normalized_trace:
            raise CanvasGenerationError(
                message,
                trace=normalized_trace,
                finish_reason=finish_reason,
            )
        raise RuntimeError(message)
    results = []
    for item in data.get("images") or []:
        if item.get("thought") is True:
            continue
        encoded = item.get("data") or ""
        if len(encoded) > MAX_IMAGE_BYTES * 4 // 3 + 4:
            raise RuntimeError("Canvas 返回图片超过 20 MB，未保存。")
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(raw)) as image:
            mime = Image.MIME.get(image.format, "")
            image.verify()
        suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime)
        if not suffix or item.get("mimeType") != mime:
            raise RuntimeError("Canvas 返回的图片格式与实际内容不一致。")
        row = {"provider": "Gemini Canvas", "mode": mode, "source_id": source_id,
               "bytes": raw, "suffix": suffix, "mime": mime}
        if normalized_trace:
            row["trace"] = normalized_trace
        results.append(row)
    if not results:
        raise RuntimeError("Gemini Canvas 未返回真实图片；本次没有生成资产。")
    if count == 1 and len(results) > 1:
        # 多图/草稿中间图场景下，单张修图取最后一张完整终图。
        return [results[-1]]
    return results


_REQUEST_SCRIPT = """async (url, payload, timeoutMs) => {
    try {
        const signal = (timeoutMs > 0 && typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function')
            ? AbortSignal.timeout(timeoutMs) : undefined;
        const response = await window.fetch(url, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload),
            ...(signal ? {signal} : {}),
        });
        const text = await response.text();
        let data;
        try { data = JSON.parse(text); }
        catch {
            const redirectedToLogin = Boolean(response.redirected && /^https:\\/\\/accounts\\.google\\.com\\//.test(response.url || ''));
            return {
                authenticationRequired: response.status === 401 || redirectedToLogin,
                rateLimited: response.status === 429,
                status: response.status,
                error: `Canvas 返回非 JSON 响应（HTTP ${response.status}）`,
            };
        }
        if (!response.ok || data.error) return {
            authenticationRequired: response.status === 401 || data.error?.status === 'UNAUTHENTICATED',
            rateLimited: response.status === 429 || data.error?.status === 'RESOURCE_EXHAUSTED',
            status: response.status,
            error: `Canvas 请求失败（HTTP ${response.status}）：${data.error?.message || '未提供原因'}`,
        };
        const allParts = (data.candidates || []).flatMap(c => c.content?.parts || []).filter(Boolean);
        const images = allParts
            .filter(p => p.thought !== true)
            .map(p => p.inlineData || p.inline_data)
            .filter(p => p && p.data && (p.mimeType || p.mime_type || '').startsWith('image/'))
            .map(p => ({data: p.data, mimeType: p.mimeType || p.mime_type}));
        const thoughtImageCount = allParts
            .filter(p => p.thought === true)
            .map(p => p.inlineData || p.inline_data)
            .filter(p => p && p.data && (p.mimeType || p.mime_type || '').startsWith('image/')).length;
        const responseText = allParts
            .filter(p => p.thought !== true && typeof p.text === 'string' && p.text.trim())
            .map(p => p.text.trim()).join('\\n\\n').slice(0, 2000);
        const thoughtSummary = allParts
            .filter(p => p.thought === true && typeof p.text === 'string' && p.text.trim())
            .map(p => p.text.trim()).join('\\n\\n').slice(0, 2000);
        const hasThoughtSignature = allParts.some(p => Boolean(p.thoughtSignature || p.thought_signature));
        const um = data.usageMetadata || {};
        const invocations = Array.isArray(um.modelInvocationTokenCounts) ? um.modelInvocationTokenCounts : [];
        let thoughtTokens = typeof um.thoughtsTokenCount === 'number' ? um.thoughtsTokenCount : null;
        if (thoughtTokens === null && invocations.length) {
            const internalTextSum = invocations.reduce((acc, inv) => {
                const details = Array.isArray(inv?.candidatesTokensDetails) ? inv.candidatesTokensDetails : [];
                return acc + details.filter(d => d?.modality === 'TEXT' && typeof d.tokenCount === 'number')
                    .reduce((s, d) => s + d.tokenCount, 0);
            }, 0);
            if (internalTextSum > 0) thoughtTokens = internalTextSum;
        }
        const usage = {};
        if (typeof um.promptTokenCount === 'number') usage.prompt_tokens = um.promptTokenCount;
        if (typeof um.candidatesTokenCount === 'number') usage.output_tokens = um.candidatesTokenCount;
        if (typeof um.totalTokenCount === 'number') usage.total_tokens = um.totalTokenCount;
        if (typeof thoughtTokens === 'number') usage.thought_tokens = thoughtTokens;
        if (invocations.length) usage.invocation_rounds = invocations.length;
        const trace = {
            actual_model_version: data.modelVersion || '',
            response_id: data.responseId || '',
            finish_reason: data.candidates?.[0]?.finishReason || '',
            response_text: responseText,
            thought_summary: thoughtSummary,
            thought_image_count: thoughtImageCount,
            has_thought_signature: hasThoughtSignature,
            usage,
        };
        if (!images.length) return {error: `Canvas 未返回图片：${
            data.promptFeedback?.blockReason || data.candidates?.[0]?.finishReason || '未提供原因'}`, trace};
        return {images, trace};
    } catch (error) {
        const timedOut = error?.name === 'TimeoutError' || error?.name === 'AbortError';
        return {
            timedOut,
            error: timedOut
                ? 'Canvas 请求超时，结果未知，请核对浏览器结果后再决定是否重试；不会自动重发。'
                : `Canvas 请求未完成：${error?.message || String(error)}`,
        };
    }
}"""


def _sleep_cancellable(seconds: float) -> None:
    if seconds <= 0:
        return
    deadline = time.monotonic() + seconds
    while True:
        check_cancellation()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.25, remaining))


class GeminiCanvasProvider:
    provider_id = "gemini_canvas"

    def supports(self, model, capability) -> bool:
        return capability == CAPABILITY_IMAGE_EDIT and is_canvas_model(model)

    def _run_once(
        self,
        request: AiImageEditRequest,
        model: dict[str, Any],
        url: str,
        payload: dict[str, Any],
        force_login: bool,
        *,
        allow_interactive: bool = True,
    ) -> tuple[dict[str, Any], bool, str, str, float]:
        timeout_ms = max(1000, int(request.timeout_seconds * 1000))
        request_id = uuid4().hex
        sent_at = time.monotonic()
        token = _active_generation_request.set(request_id)
        try:
            connection_cm = (
                _connection(request.app_dir, model, request.timeout_seconds, force_login)
                if allow_interactive
                else _connection(request.app_dir, model, request.timeout_seconds, force_login, allow_interactive=False)
            )
            with connection_cm as (cdp, session, context):
                reused_warm = bool(getattr(cdp, "reused_warm", False))
                page_id = str(getattr(cdp, "id", "") or "")
                sent_at = time.monotonic()
                check_cancellation()
                try:
                    data = _evaluate(
                        cdp,
                        f"({_REQUEST_SCRIPT})({json.dumps(url)}, {json.dumps(payload)}, {timeout_ms})",
                        session_id=session, context_id=context, timeout=request.timeout_seconds + 15,
                    )
                except (TimeoutError, OSError, RuntimeError) as exc:
                    if hasattr(cdp, "reusable"):
                        cdp.reusable = False
                    detail = str(exc).strip()
                    suffix = f"（{detail}）" if detail else ""
                    raise RuntimeError(f"Canvas 请求结果未知，请核对浏览器结果后再决定是否重试；不会自动重发。{suffix}") from exc
                if isinstance(data, dict) and data.get("timedOut"):
                    if hasattr(cdp, "reusable"):
                        cdp.reusable = False
                    raise RuntimeError(str(data.get("error") or "Canvas 请求超时，结果未知，请核对浏览器结果后再决定是否重试；不会自动重发。"))
                if isinstance(data, dict) and data.get("authenticationRequired"):
                    if hasattr(cdp, "reusable"):
                        cdp.reusable = False
                    if hasattr(cdp, "close_on_exit"):
                        cdp.close_on_exit = True
        finally:
            _active_generation_request.reset(token)
        if not isinstance(data, dict):
            raise RuntimeError("Canvas 返回无效结果。")
        return data, reused_warm, page_id, request_id, sent_at

    def edit_images(self, request: AiImageEditRequest) -> list[dict[str, Any]]:
        if request.count != 1:
            raise ValueError("Canvas 每张原图只生成一张结果，请使用现有图片批次处理多张原图。")
        if not request.prompt.strip() or not request.images:
            raise ValueError("Canvas 修图需要源图片和修改说明。")
        name = str(request.model.get("model") or "").strip() or DEFAULT_IMAGE_MODEL
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,160}", name):
            raise ValueError("Canvas 图片模型名称格式无效。")
        thinking_level = normalize_canvas_thinking_level(request.model.get("thinking_level"))
        effective_thinking_level = (
            (thinking_level or DEFAULT_GEMINI_CANVAS_THINKING_LEVEL)
            if canvas_model_supports_thinking_level(name)
            else ""
        )
        aspect_ratio = normalize_image_aspect_ratio(getattr(request, "aspect_ratio", ""))
        raw_modalities = getattr(request, "response_modalities", None)
        modalities = [
            mod
            for item in (raw_modalities or DEFAULT_CANVAS_RESPONSE_MODALITIES)
            if (mod := str(item or "").strip().upper()) in {"TEXT", "IMAGE"}
        ]
        if "IMAGE" not in modalities:
            modalities.append("IMAGE")
        modalities = list(dict.fromkeys(modalities))
        raw_max_tokens = getattr(request, "max_output_tokens", None)
        effective_max_tokens = (
            int(raw_max_tokens)
            if isinstance(raw_max_tokens, int) and not isinstance(raw_max_tokens, bool) and raw_max_tokens >= 1024
            else DEFAULT_CANVAS_MAX_OUTPUT_TOKENS
        )
        generation_config: dict[str, Any] = {
            "responseModalities": modalities,
            "maxOutputTokens": effective_max_tokens,
        }
        if aspect_ratio:
            generation_config["imageConfig"] = {"aspectRatio": aspect_ratio}
        if effective_thinking_level:
            generation_config["thinkingConfig"] = {"thinkingLevel": effective_thinking_level.upper()}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{name}:generateContent?key="
        results = []
        groups = [request.images] if request.combine_references else [[item] for item in request.images]
        for group in groups:
            payload = {"contents": [{"parts": [{"text": request.prompt}, *[_source_part(request.app_dir, item) for item in group]]}],
                       "generationConfig": generation_config}
            candidates = _select_candidate_profiles(request.model, claim_first=False)
            slot_deadline = time.monotonic() + max(1, request.timeout_seconds) + gemini_browser_session.LOGIN_WAIT_SECONDS
            tried: set[str] = set()
            data: dict[str, Any] = {}
            exec_started: float | None = None
            first_sent_at: float | None = None
            attempts = 0
            retried_reasons: list[str] = []
            while True:
                remaining_candidates = [candidate for candidate in candidates if candidate not in tried]
                if not remaining_candidates:
                    break
                profile = _claim_next_candidate_profile(remaining_candidates, slot_deadline)
                tried.add(profile)
                has_next = any(candidate not in tried for candidate in candidates)
                effective_model = request.model if not is_browser_bound() else {**request.model, "browser_profile": profile}
                if exec_started is None:
                    exec_started = time.monotonic()
                try:
                    attempts += 1
                    try:
                        data, reused_warm, page_id, req_id, sent_at = self._run_once(
                            request,
                            effective_model,
                            url,
                            payload,
                            False,
                            allow_interactive=not has_next,
                        )
                    except gemini_browser_session.CanvasAccountRestricted as exc:
                        check_cancellation()
                        _invalidate_warm_profile(profile)
                        _sync_account_status(
                            profile,
                            status="restricted",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        if has_next:
                            retried_reasons.append("restricted_switch_account")
                            continue
                        raise
                    except gemini_browser_session.CanvasLoginRequired as exc:
                        check_cancellation()
                        _invalidate_warm_profile(profile)
                        _sync_account_status(
                            profile,
                            status="login_required",
                            last_error=str(exc),
                            only_if_exists=True,
                            force=True,
                        )
                        if has_next:
                            retried_reasons.append("login_required_switch_account")
                            continue
                        raise
                    except (CanvasPreparationError, gemini_browser_session.CanvasPreparationTimeout):
                        check_cancellation()
                        _invalidate_warm_profile(profile)
                        if has_next:
                            retried_reasons.append("prep_error_switch_account")
                            continue
                        raise
                    now_after_run = time.monotonic()
                    if first_sent_at is None and isinstance(sent_at, (int, float)) and 0 < sent_at <= now_after_run:
                        first_sent_at = float(sent_at)
                    if data.get("rateLimited"):
                        _mark_rate_limited(profile, str(data.get("error") or ""), request_id=req_id, sent_at=sent_at)
                        if has_next:
                            retried_reasons.append("rate_limited")
                            continue
                        break
                    if data.get("authenticationRequired"):
                        _invalidate_warm_profile(profile, page_id=page_id)
                        if reused_warm:
                            # 长批次复用热页后可能仅是 iframe 短期转发态失效；先关闭旧页并静默重开新页，避免直接弹窗打断或误判掉线。
                            _sleep_cancellable(AUTH_RETRY_SETTLE_SECONDS)
                            retried_reasons.append("auth_warm_reopen")
                            attempts += 1
                            try:
                                data, _, retry_page_id, retry_req_id, retry_sent_at = self._run_once(
                                    request,
                                    effective_model,
                                    url,
                                    payload,
                                    False,
                                    allow_interactive=not has_next,
                                )
                            except gemini_browser_session.CanvasAccountRestricted as exc:
                                check_cancellation()
                                _invalidate_warm_profile(profile)
                                _sync_account_status(
                                    profile,
                                    status="restricted",
                                    last_error=str(exc),
                                    only_if_exists=True,
                                    force=True,
                                )
                                if has_next:
                                    retried_reasons.append("restricted_switch_account")
                                    continue
                                raise
                            except gemini_browser_session.CanvasLoginRequired as exc:
                                check_cancellation()
                                retry_page_id = ""
                                retry_req_id = ""
                                retry_sent_at = time.monotonic()
                                data = {
                                    "authenticationRequired": True,
                                    "error": str(exc) or str(data.get("error") or ""),
                                }
                            except (CanvasPreparationError, gemini_browser_session.CanvasPreparationTimeout):
                                check_cancellation()
                                _invalidate_warm_profile(profile)
                                if has_next:
                                    retried_reasons.append("prep_error_switch_account")
                                    continue
                                raise
                            if data.get("rateLimited"):
                                _mark_rate_limited(profile, str(data.get("error") or ""), request_id=retry_req_id, sent_at=retry_sent_at)
                                if has_next:
                                    retried_reasons.append("rate_limited")
                                    continue
                                break
                            if not data.get("authenticationRequired"):
                                if data.get("images"):
                                    _record_profile_success(profile, request_id=retry_req_id)
                                break
                            _invalidate_warm_profile(profile, page_id=retry_page_id)
                        _sync_account_status(profile, status="login_required", last_error=str(data.get("error") or ""), only_if_exists=True, force=True)
                        if has_next:
                            retried_reasons.append("auth_switch_account")
                            continue
                        # 仅对明确未通过认证且没有其他可用账号的拒绝回执重新登录；超时、断连和额度错误不重发。
                        retried_reasons.append("auth_relogin")
                        attempts += 1
                        data, _, login_page_id, login_req_id, login_sent_at = self._run_once(request, effective_model, url, payload, True)
                        if data.get("rateLimited"):
                            _mark_rate_limited(profile, str(data.get("error") or ""), request_id=login_req_id, sent_at=login_sent_at)
                        elif data.get("authenticationRequired"):
                            _invalidate_warm_profile(profile, page_id=login_page_id)
                            _sync_account_status(
                                profile,
                                status="login_required",
                                last_error=str(data.get("error") or ""),
                                only_if_exists=True,
                                force=True,
                            )
                        else:
                            _clear_rate_limit(profile, clear_throttle=True)
                            if data.get("images"):
                                _record_profile_success(profile, request_id=login_req_id)
                        break
                    if data.get("images"):
                        _record_profile_success(profile, request_id=req_id)
                        break
                    empty_reason = str(
                        (data.get("trace") or {}).get("finish_reason")
                        if isinstance(data.get("trace"), dict)
                        else ""
                    ).strip().upper()
                    if empty_reason in EMPTY_IMAGE_RETRY_FINISH_REASONS:
                        # 偶发 MAX_TOKENS / STOP 无图属于明确未出图，原地静默兜底重试 1 次，避免整套里偶发红叉。
                        _sleep_cancellable(EMPTY_IMAGE_RETRY_SETTLE_SECONDS)
                        retried_reasons.append(f"empty_image_{empty_reason.lower()}")
                        attempts += 1
                        try:
                            data, _, retry_page_id, retry_req_id, retry_sent_at = self._run_once(
                                request, effective_model, url, payload, False, allow_interactive=False,
                            )
                        except gemini_browser_session.CanvasAccountRestricted as exc:
                            check_cancellation()
                            _invalidate_warm_profile(profile)
                            _sync_account_status(
                                profile,
                                status="restricted",
                                last_error=str(exc),
                                only_if_exists=True,
                                force=True,
                            )
                            if has_next:
                                retried_reasons.append("restricted_switch_account")
                                continue
                            raise
                        except gemini_browser_session.CanvasLoginRequired as exc:
                            check_cancellation()
                            _invalidate_warm_profile(profile)
                            _sync_account_status(
                                profile,
                                status="login_required",
                                last_error=str(exc),
                                only_if_exists=True,
                                force=True,
                            )
                            if has_next:
                                retried_reasons.append("login_required_switch_account")
                                continue
                            raise
                        except (CanvasPreparationError, gemini_browser_session.CanvasPreparationTimeout):
                            check_cancellation()
                            _invalidate_warm_profile(profile)
                            if has_next:
                                retried_reasons.append("prep_error_switch_account")
                                continue
                            raise
                        if data.get("rateLimited"):
                            _mark_rate_limited(profile, str(data.get("error") or ""), request_id=retry_req_id, sent_at=retry_sent_at)
                            if has_next:
                                retried_reasons.append("rate_limited")
                                continue
                        elif data.get("authenticationRequired"):
                            _invalidate_warm_profile(profile, page_id=retry_page_id)
                            _sync_account_status(
                                profile,
                                status="login_required",
                                last_error=str(data.get("error") or ""),
                                only_if_exists=True,
                                force=True,
                            )
                            if has_next:
                                retried_reasons.append("auth_switch_account")
                                continue
                        elif data.get("images"):
                            _record_profile_success(profile, request_id=retry_req_id)
                    break
                finally:
                    _release_profile_claim(profile)
            now_done = time.monotonic()
            elapsed_origin = first_sent_at if first_sent_at is not None else (exec_started if exec_started is not None else now_done)
            raw_trace = dict(data.get("trace")) if isinstance(data.get("trace"), dict) else {}
            merged_trace = normalize_image_trace({
                **raw_trace,
                "channel": "gemini_canvas",
                "provider": "Gemini Canvas",
                "requested_model": name,
                "elapsed_ms": max(0, int((now_done - elapsed_origin) * 1000)),
                "attempts": attempts,
                "retried_reasons": retried_reasons,
                "request_params": {
                    "mode": request.mode,
                    "aspect_ratio": aspect_ratio,
                    "thinking_level": effective_thinking_level,
                    "combine_references": bool(request.combine_references),
                    "reference_count": len(group),
                    "response_modalities": modalities,
                    **({"max_output_tokens": effective_max_tokens} if effective_max_tokens is not None else {}),
                },
            })
            results.extend(_decode_results(
                data, "" if request.combine_references else str(group[0].get("id") or ""), request.mode,
                count=request.count, trace=merged_trace,
            ))
        return results


__all__ = [
    "GeminiCanvasProvider",
    "check_canvas_connection",
    "is_canvas_model",
    "list_canvas_accounts",
    "login_canvas_account",
    "logout_canvas_account",
    "toggle_canvas_account",
]
