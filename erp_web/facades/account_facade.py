"""个人账号与管理员用户管理的 HTTP 编排。"""
from http.cookies import SimpleCookie
import os

from erp_web.schemas.accounts import AccountError, SESSION_COOKIE, SESSION_SECONDS, public_user, validate_display_name
from erp_web.services.account_service import login_device
from erp_web.schemas.newapi import NewAPIConnectionInfo, NewAPIAuthorizationPreview, NewAPILaunch
from erp_web.services import registration_verification
from erp_web.services.account_request import account_runtime, client_ip
from erp_web.services.alibaba_authorization_service import admin_set_user_onebound_balance, admin_users_onebound_quotas


def _require_session(handler, *, admin=False):
    session = getattr(handler, "account_session", None)
    if session is None:
        raise AccountError("请先登录。", status_code=401, error_code="UNAUTHENTICATED")
    if admin and session.user["role"] != "admin":
        raise AccountError("需要管理员权限。", status_code=403, error_code="FORBIDDEN")
    return session


def _cookie(handler, token):
    cookie = SimpleCookie()
    cookie[SESSION_COOKIE] = token
    value = cookie[SESSION_COOKIE]
    value["httponly"] = True
    value["samesite"] = "Lax"
    value["path"] = "/"
    value["max-age"] = SESSION_SECONDS if token else 0
    if os.environ.get("ERP_PUBLIC_URL", "").startswith("https://"):
        value["secure"] = True
    handler.account_set_cookie = value.OutputString()


def session(handler, parsed=None):
    value = getattr(handler, "account_session", None)
    return {"ok": True, "user": public_user(value.user) if value else None,
            "csrf_token": value.csrf_token if value else "",
            "initialized": account_runtime(handler).store.admin() is not None}


def registration_config(handler, parsed=None):
    return {"ok": True, "site_key": os.environ.get("ERP_TURNSTILE_SITE_KEY", "")}


def registration_code(handler, body):
    return registration_verification.issue_code(account_runtime(handler).service, body, client_ip(handler))


def register(handler, body):
    runtime = account_runtime(handler)
    runtime.service.limit("register", body["email"], client_ip(handler))
    digest = registration_verification.verified_digest(body["email"], body["email_code"])
    return {"ok": True, "user": runtime.service.create(body, registration_digest=digest)}


def login(handler, body):
    runtime = account_runtime(handler)
    runtime.service.limit("login", body["email"], client_ip(handler))
    device = login_device(handler.headers.get("User-Agent", ""), handler.headers.get("X-Champion-Client", ""))
    token, value = runtime.service.login(body, device=device)
    previous = getattr(handler, "account_session", None)
    if previous:
        try:
            runtime.newapi.logout(previous)
        except Exception:
            # 新登录尚未交给客户端；保留旧登录并收回未使用的凭据。
            runtime.store.revoke_session(value.token_hash)
            raise
        runtime.disconnect(previous.user["id"], previous.token_hash)
    last_login_at = runtime.store.confirm_login(value)
    _cookie(handler, token)
    return {"ok": True, "user": {**public_user(value.user), "last_login_at": last_login_at}, "csrf_token": value.csrf_token}


def logout(handler, body):
    value = _require_session(handler)
    runtime = account_runtime(handler)
    runtime.newapi.logout(value)
    runtime.disconnect(value.user["id"], value.token_hash)
    _cookie(handler, "")
    return {"ok": True, "newapi_sync_pending": False}


def password(handler, body):
    value = _require_session(handler)
    runtime = account_runtime(handler)
    runtime.service.change_password(value, body)
    runtime.disconnect(value.user["id"])
    _cookie(handler, "")
    return {"ok": True, "newapi_sync_pending": runtime.newapi.sync(value.user["id"])}


def devices(handler, query):
    value = _require_session(handler)
    return {"ok": True, "items": account_runtime(handler).store.devices(value)}


def _end_logins(runtime, user_id, **scope):
    revoked = runtime.store.revoke_logins(user_id, **scope)
    for digest in revoked:
        runtime.disconnect(user_id, digest)
    return {"ok": True, "count": len(revoked), "newapi_sync_pending": runtime.newapi.sync(user_id)}


def logout_others(handler, body):
    value = _require_session(handler)
    return _end_logins(account_runtime(handler), value.user["id"], keep=value.token_hash)


def sign_out_user(handler, body):
    actor = _require_session(handler, admin=True)
    return _end_logins(account_runtime(handler), body["user_id"], actor_id=actor.user["id"])


def rename_self(handler, body):
    value = _require_session(handler)
    user = account_runtime(handler).rename(value.user["id"], validate_display_name(body["display_name"]))
    return {"ok": True, "user": public_user(user)}


def rename_user(handler, body):
    actor = _require_session(handler, admin=True)
    user = account_runtime(handler).rename(body["user_id"], validate_display_name(body["display_name"]),
                                          actor_id=actor.user["id"])
    return {"ok": True, "user": public_user(user)}


def _pagination(query):
    try:
        page = int((query.get("page") or ["1"])[0])
        limit = int((query.get("limit") or ["30"])[0])
        if not 1 <= page <= 2_147_483_647 or not 1 <= limit <= 100:
            raise ValueError
    except ValueError as exc:
        raise AccountError("分页参数无效。") from exc
    return page, limit


def admin_events(handler, query):
    _require_session(handler, admin=True)
    page, limit = _pagination(query)

    def param(name):
        return (query.get(name) or [""])[0].strip()

    try:
        start = int(param("start") or 0)
        end = int(param("end") or 253402300800)
        if not 0 <= start < end <= 253402300800:
            raise ValueError
    except ValueError as exc:
        raise AccountError("查询时间范围无效。") from exc
    return {"ok": True, **account_runtime(handler).store.admin_events(
        actor=param("actor"), target=param("target"), action=param("action"),
        start=start, end=end, page=page, limit=limit)}


def audit_shared_change(handler, response):
    """只记录成功写入的配置类别，不复制请求、凭据或回执。"""
    if response[1] == 200:
        actor = _require_session(handler, admin=True)
        detail = {
            "/api/admin/settings": "保存企业共享配置",
            "/api/image-hosting/save": "保存图片托管配置",
            "/api/image-hosting/default": "修改默认图片托管",
            "/api/image-hosting/delete": "删除图片托管配置",
        }[handler.path]
        account_runtime(handler).store.record_admin_event(actor.user["id"], "settings", detail=detail)
    return response


def users(handler, query):
    _require_session(handler, admin=True)
    page, limit = _pagination(query)
    runtime = account_runtime(handler)
    raw_rows = runtime.store.users()
    search = (query.get("q") or [""])[0].strip().casefold()
    if search:
        raw_rows = [u for u in raw_rows if search in u["email"] or search in u["display_name"].casefold()]
    state = (query.get("status") or [""])[0]
    if state not in {"", "enabled", "disabled"}:
        raise AccountError("账号状态无效。")
    counts = {key: sum(u["status"] == key for u in raw_rows) for key in ("enabled", "disabled")}
    if state:
        raw_rows = [u for u in raw_rows if u["status"] == state]
    total = len(raw_rows)
    sliced = raw_rows[(page - 1) * limit:page * limit]
    quotas = admin_users_onebound_quotas(runtime, sliced)
    items = [{**public_user(u), "onebound_quota": quotas[u["id"]]} for u in sliced]
    return {"ok": True, "items": items, "page": page, "limit": limit, "total": total, "counts": counts}


def set_onebound_quota(handler, body):
    actor = _require_session(handler, admin=True)
    runtime = account_runtime(handler)
    result = admin_set_user_onebound_balance(
        runtime,
        body["user_id"],
        body["target_balance"],
        expected_balance=body.get("expected_balance"),
        expected_member_id=body.get("expected_member_id"),
        note=body.get("note", ""),
    )
    if result["changed"]:
        detail = f"买家 {result['member_id']}，{result['previous_balance']} → {result['balance']} 次"
        note = body.get("note", "").strip()[:200]
        runtime.store.record_admin_event(actor.user["id"], "quota", body["user_id"],
                                         detail + (f"，{note}" if note else ""))
    return result


def create_user(handler, body):
    actor = _require_session(handler, admin=True)
    return {"ok": True, "user": account_runtime(handler).service.create(body, actor_id=actor.user["id"])}


def status(handler, body):
    actor = _require_session(handler, admin=True)
    runtime = account_runtime(handler)
    runtime.store.set_status(body["user_id"], body["status"], actor_id=actor.user["id"])
    if body["status"] == "disabled":
        runtime.disconnect(body["user_id"])
    return {"ok": True, "newapi_sync_pending": runtime.newapi.sync(body["user_id"])}


def reset_password(handler, body):
    actor = _require_session(handler, admin=True)
    runtime = account_runtime(handler)
    runtime.service.reset_password(body, actor_id=actor.user["id"])
    runtime.disconnect(body["user_id"])
    return {"ok": True, "newapi_sync_pending": runtime.newapi.sync(body["user_id"])}


def newapi_info(handler, query) -> NewAPIConnectionInfo:
    value = _require_session(handler)
    runtime = account_runtime(handler)
    bridge = runtime.newapi
    return {"ok": True, "configured": bridge.configured,
            "url": bridge.public_url + "/sign-in?force_erp=true" if bridge.configured else "",
            "sync_pending": bridge.configured and bool(runtime.store.newapi_pending(value.user["id"]))}


def newapi_preview(handler, body) -> NewAPIAuthorizationPreview:
    value = _require_session(handler)
    runtime = account_runtime(handler)
    runtime.service.limit("newapi-preview", value.user["email"], client_ip(handler))
    flow = runtime.newapi.flow(body["code"])
    return {"ok": True, "target": flow["target"], "expires_at": flow["expires_at"], "code": body["code"]}


def newapi_authorize(handler, body):
    return account_runtime(handler).newapi.authorize(_require_session(handler), body, client_ip(handler))


def newapi_launch(handler, body) -> NewAPILaunch:
    origin = handler.headers.get("Origin") or os.environ.get("ERP_PUBLIC_URL") or "http://" + handler.headers["Host"]
    return account_runtime(handler).newapi.launch(_require_session(handler), body, origin.rstrip("/"), client_ip(handler))


def newapi_launch_exchange(handler, body):
    return account_runtime(handler).store.exchange_newapi_launch(body)


def newapi_exchange(handler, body):
    return account_runtime(handler).store.exchange_newapi_ticket(body)


def newapi_session(handler, body):
    return {"active": account_runtime(handler).newapi.session_active(body["user_id"], body["session_ref"])}


def newapi_user(handler, body):
    return account_runtime(handler).store.newapi_user_info(body["user_id"])
