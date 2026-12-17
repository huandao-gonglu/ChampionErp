"""Gemini 专用浏览器的无窗口运行与交互登录，不发送模型请求。"""

from contextlib import contextmanager
import time
from urllib.parse import quote, urlsplit

from erp_shared.browser_connection_config import normalize_browser_proxy
from .embedded_browser import EmbeddedPage, is_navigation_error, request

from . import browser_ai_runtime
from .operation import check_cancellation

LOGIN_WAIT_SECONDS = 300
LOGIN_SETTLE_SECONDS = 3.0


class CanvasPreparationTimeout(TimeoutError):
    """等待登录或会话空闲超时，尚未提交本次修图。"""
    code = "CANVAS_REQUEST_NOT_SENT"
    outcome_unknown = False


class CanvasLoginTimeout(CanvasPreparationTimeout):
    """显示验证页后仍未完成验证，与等待浏览器空闲超时区分。"""


class CanvasLoginRequired(RuntimeError):
    """非交互状态检查发现尚未登录 Google 账号。"""
    code = "CANVAS_LOGIN_REQUIRED"
    outcome_unknown = False


class CanvasAccountRestricted(RuntimeError):
    """Google 账号被限制访问 Gemini（如跳转到 myaccount.google.com/restrictions）。"""
    code = "CANVAS_ACCOUNT_RESTRICTED"
    outcome_unknown = False


_AUTH_SCRIPT = r"""(() => {
    const links = [...document.querySelectorAll('a[href]')];
    // 分享页可能收起账号头像；登录判断不能依赖它的布局宽度。
    const accountLink = links.find(e => {
        try { const u = new URL(e.href); return u.hostname === 'accounts.google.com'
            && u.pathname === '/SignOutOptions'; } catch { return false; }
    });
    const signIn = links.some(e => {
        try { const u = new URL(e.href); return u.hostname === 'accounts.google.com'
            && (u.pathname.includes('ServiceLogin') || u.pathname.includes('/signin/')); }
        catch { return false; }
    }) || (
        location.hostname === 'gemini.google.com'
        && document.readyState === 'complete'
        && !accountLink
        && [...document.querySelectorAll('a,button,[role="button"]')].some(el => {
            const text = (el.textContent || el.getAttribute?.('aria-label') || '').replace(/\s+/g, ' ').trim().toLowerCase();
            return text === 'sign in' || text === '登录' || text === '登入';
        })
    );
    const challenge = location.pathname.startsWith('/sorry/') ||
        [...document.querySelectorAll('iframe[src*="recaptcha"]')].some(frame => {
            const rect = frame.getBoundingClientRect()
            return !frame.closest('.grecaptcha-badge') && frame.checkVisibility({opacityProperty: true, visibilityProperty: true})
                && rect.width > 100 && rect.height > 50 && rect.right > 0 && rect.bottom > 0
                && rect.left < innerWidth && rect.top < innerHeight
        });
    const restricted = location.hostname === 'myaccount.google.com'
        && /^\/restrictions(?:\/|$)/i.test(location.pathname);
    const signedIn = !challenge && !restricted && location.hostname === 'gemini.google.com' && Boolean(accountLink);
    let email = '';
    let name = '';
    if (signedIn) {
        const emailPattern = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
        const labelCandidates = [];
        for (const el of [accountLink, accountLink?.parentElement, accountLink?.querySelector('img')]) {
            if (!el) continue;
            for (const attr of ['aria-label', 'title', 'alt']) {
                const text = (el.getAttribute?.(attr) || '').trim();
                if (text) labelCandidates.push(text);
            }
        }
        for (const label of labelCandidates) {
            const match = label.match(emailPattern);
            if (match) {
                email = match[0];
                const before = label.slice(0, match.index)
                    .replace(/^(?:Google\s*(?:账号|帳號|Account)\s*[:：]?\s*)/i, '')
                    .replace(/[\s()（）\n]+$/g, '')
                    .trim();
                if (before && before.length <= 100) name = before;
                break;
            }
        }
        if (!email) {
            const wizEmail = typeof window.WIZ_global_data?.oPEP7c === 'string' ? window.WIZ_global_data.oPEP7c.trim() : '';
            if (emailPattern.test(wizEmail)) email = wizEmail.match(emailPattern)[0];
        }
        if (!email) {
            const headerNode = document.querySelector('[role="banner"] [aria-label*="@"], header [aria-label*="@"], [data-email*="@"]');
            const raw = (headerNode?.getAttribute?.('data-email') || headerNode?.getAttribute?.('aria-label') || '').trim();
            const match = raw.match(emailPattern);
            if (match) email = match[0];
        }
    }
    const onGoogleAuth = location.hostname === 'accounts.google.com'
        || location.hostname === 'accounts.youtube.com'
        || location.hostname === 'gds.google.com'
        || /^accounts\.google\.[a-z.]+$/.test(location.hostname)
        || /^consent\.google\.[a-z.]+$/.test(location.hostname);
    return {
        signedIn,
        restricted,
        signInPrompt: signIn && !challenge && !onGoogleAuth,
        loginRequired: !restricted && (challenge || onGoogleAuth || signIn),
        email,
        name,
    };
})()"""


def _auth_state(cdp) -> str:
    try:
        value = browser_ai_runtime._evaluate(cdp, _AUTH_SCRIPT, timeout=5)
    except RuntimeError as error:
        if is_navigation_error(error):
            return "loading"
        raise
    if isinstance(value, dict):
        if value.get("signedIn"):
            email = str(value.get("email") or "").strip()
            name = str(value.get("name") or "").strip()
            if email:
                cdp.account_email = email
            if name:
                cdp.account_name = name
            return "signed_in"
        if value.get("restricted"):
            return "restricted"
        if value.get("redirecting"):
            return "redirecting"
        if value.get("signInPrompt"):
            return "sign_in_prompt"
        if value.get("loginRequired"):
            return "login_required"
    return "loading"


def _wait_auth_state(
    cdp, timeout: float, *, wait_for_login: bool = False,
) -> str:
    deadline = time.monotonic() + timeout
    pending_state = ""
    pending_since = 0.0
    while True:
        check_cancellation()
        state = _auth_state(cdp)
        check_cancellation()
        if state == "signed_in" or (state == "restricted" and not wait_for_login):
            return state
        now = time.monotonic()
        # 分享页刚载入时可能先显示登录链接，再恢复账号头像。只接受连续稳定的登录提示。
        if state != pending_state:
            pending_state, pending_since = state, now
        if not wait_for_login and state in {"sign_in_prompt", "login_required"} and now - pending_since >= LOGIN_SETTLE_SECONDS:
            return state
        if now >= deadline:
            if wait_for_login:
                if state == "restricted":
                    raise CanvasAccountRestricted("当前 Google 账号仍处于受限状态，请先在 Google 账号页面解除限制后再试。")
                raise CanvasLoginTimeout("等待 Google 登录超时，本次尚未发送修图请求。登录后可重新执行。")
            raise RuntimeError("Gemini 页面未能完成加载，请检查网络和代理；本次尚未发送修图请求。")
        if state == "redirecting" or (wait_for_login and state in {"login_required", "loading"}):
            request('recover_login', page=cdp.id, expression=_AUTH_SCRIPT)
        time.sleep(0.5)


def _confirm_login(page, state: str, *, allow_interactive: bool, visible: bool, show_restriction: bool) -> bool:
    if state == "signed_in":
        return visible
    if state == "restricted" and not show_restriction:
        raise CanvasAccountRestricted("当前 Google 账号被限制访问 Gemini，请在设置中查看限制或前往 Google 账号页面处理。")
    if not allow_interactive:
        raise CanvasLoginRequired("当前 Google 账号需要登录或完成验证，请重新登录。")
    if not visible:
        page.show()
    _wait_auth_state(page, LOGIN_WAIT_SECONDS, wait_for_login=True)
    return True


def _check_page_login(
    page, url: str, login_url: str, timeout: int, *, force_login: bool, visible: bool, allow_interactive: bool,
) -> None:
    if visible:
        _wait_auth_state(page, LOGIN_WAIT_SECONDS, wait_for_login=True)
    else:
        state = _wait_auth_state(page, timeout)
        # 仅普通登录提示允许转到 Google 官方入口。验证码、受限页保留在原页。
        if state == "sign_in_prompt" and not force_login:
            request("navigate", page=page.id, url=login_url)
            state = _wait_auth_state(page, timeout)
        elif state == "signed_in" and not force_login:
            return
        visible = _confirm_login(
            page, state, allow_interactive=allow_interactive, visible=False, show_restriction=force_login,
        )

    current = urlsplit(browser_ai_runtime._evaluate(page, "location.href"))
    wanted = urlsplit(url)
    if (current.netloc, current.path) != (wanted.netloc, wanted.path):
        request("navigate", page=page.id, url=url)
        visible = _confirm_login(
            page, _wait_auth_state(page, timeout), allow_interactive=allow_interactive,
            visible=visible, show_restriction=force_login,
        )
    if visible:
        page.hide()


@contextmanager
def connect_gemini_page(
    app_dir,
    model,
    timeout: int = 45,
    *,
    force_login: bool = False,
    allow_interactive: bool = True,
    warm_page_id: str = "",
    fresh: bool = False,
    new_account: bool = False,
):
    url = browser_ai_runtime.browser_ai_url(model)
    open_kwargs = {
        'kind': 'gemini',
        'url': url,
        'profile': str(model.get('browser_profile') or '').strip() or 'canvas',
        'proxy': normalize_browser_proxy(model.get('browser_proxy')),
        'timeout': timeout,
    }
    login_url = 'https://accounts.google.com/ServiceLogin?continue=' + quote(url, safe='')
    if force_login:
        open_kwargs['initial_url'] = login_url
        open_kwargs['show'] = new_account and allow_interactive
    if fresh:
        open_kwargs['fresh'] = True
    page_id = request('open', **open_kwargs)
    page = EmbeddedPage(page_id)
    page.reused_warm = bool(warm_page_id and not (force_login or fresh) and page_id == warm_page_id)
    prepared = False
    try:
        if not page.reused_warm:
            _check_page_login(
                page, url, login_url, timeout, force_login=force_login,
                visible=bool(open_kwargs.get("show")), allow_interactive=allow_interactive,
            )
        prepared = True
        yield page
    finally:
        # 401 等需立即废弃的页面显式关闭，避免留在空闲池被下一次请求复用；超时/断连等失活页面交由桌面 finish 处理。
        if not prepared or getattr(page, 'close_on_exit', False):
            try:
                request('close', page=page_id)
            except Exception:
                pass
        elif getattr(page, 'reusable', True):
            try:
                request('release_canvas', page=page_id)
            except Exception:
                pass


__all__ = [
    "CanvasAccountRestricted", "CanvasLoginRequired", "CanvasLoginTimeout", "CanvasPreparationTimeout",
    "connect_gemini_page",
]
