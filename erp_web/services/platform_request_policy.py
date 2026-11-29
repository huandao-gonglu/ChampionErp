"""按平台响应契约识别请求拒绝；业务状态不代表接口不可用。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import re
import time

from erp_web.schemas.external_requests import QuotaPace, RequestFailure

_ACCOUNT_DISABLED_MARKERS = ("api access disabled", "account suspended", "account blocked")
_CST = timezone(timedelta(hours=8))


def _next_cst_midnight(now: float) -> float:
    day = datetime.fromtimestamp(now, _CST).date() + timedelta(days=1)
    return datetime.combine(day, datetime.min.time(), _CST).timestamp()


def _header(headers, name: str) -> str:
    if not headers:
        return ""
    value = headers.get(name)
    if value is not None:
        return str(value).strip()
    target = name.lower()
    for key, raw in headers.items():
        if str(key).lower() == target:
            return str(raw or "").strip()
    return ""


def platform_error_codes(raw, *, platform=""):
    """仅保留错误码字段中的短枚举值，拒绝自然语言或任意响应内容。"""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        return []
    if not isinstance(body, dict):
        return []
    rows = [body]
    for key in ("error", "errors"):
        value = body.get(key)
        rows.extend([value] if isinstance(value, dict) else value[:8] if isinstance(value, list) else [])
    codes = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or row.get("error_code") or
                   (row.get("errorCode") if platform == "gw.open.1688.com" else "") or "")
        allowed = re.fullmatch(r"(?:-?\d{1,8}|[A-Z][A-Z_0-9.]{1,63})", code)
        if platform == "gw.open.1688.com":
            allowed = allowed or re.fullmatch(r"(?:\d{1,8}_\d{1,8}|gw\.[A-Za-z][A-Za-z0-9]{1,60}|order(?:\.[a-z]{1,24}){1,3})", code)
        if allowed and code not in codes:
            codes.append(code)
    return codes[:8]


def _parse_retry_value(value: str, *, now: float) -> float | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        seconds = float(value)
        return now + seconds if 0 < seconds < 365 * 86400 else None
    except ValueError:
        try:
            at = parsedate_to_datetime(value).timestamp()
            return at if now < at < now + 365 * 86400 else None
        except (ValueError, TypeError, OverflowError):
            return None


def retry_after(headers, *, now=None):
    now = time.time() if now is None else now
    return _parse_retry_value(_header(headers, "Retry-After"), now=now)


def _failed_envelope(platform, body):
    """只解释已接入平台的响应信封，不把任意 JSON 的状态当作协议错误。"""
    error = body.get("error") or body.get("errors")
    if platform == "onebound":
        code = str(body.get("error_code") or "").strip()
        return bool(error) or code not in {"", "0", "0000"}
    if platform == "gw.open.1688.com":
        if body.get("success") is True or body.get("success") == "true":
            return False
        return (body.get("success") is False or body.get("success") == "false") or bool(
            body.get("errorCode") or body.get("error_code") or error
        )
    if platform == "yandex":
        return body.get("status") == "ERROR"
    if platform == "ozon":
        return body.get("code") not in (None, 0, "0", "") or bool(error)
    if platform == "mercadolibre" or platform.startswith("ai:"):
        return bool(body.get("error"))
    # 未声明的业务协议交给原适配器；HTTP 拒绝仍由统一入口处理。
    return False


def _classify_onebound(status: int, headers, body: dict, detail: str, *, now: float) -> RequestFailure:
    """万邦网关在 HTTP 200 中以 error_code 表达配额、停用与频率限制。"""
    if status >= 500 or status == 408:
        return RequestFailure("ONEBOUND_SERVER_ERROR", "万邦网关暂时不可用，请稍后重试", status=status, retryable=True)
    code = str(body.get("error_code") or "").strip()
    if code == "4013":
        return RequestFailure(
            "ONEBOUND_DAILY_RATE_LIMITED",
            "万邦今日调用次数已超限（4013），将于次日 00:00（北京时间）自动恢复",
            "account",
            resume_at=_next_cst_midnight(now),
            status=status or 200,
        )
    if code == "4008" or status == 429:
        return RequestFailure(
            "ONEBOUND_RATE_LIMITED",
            "万邦接口请求频率超限（4008），将自动退避后恢复",
            "account",
            resume_at=retry_after(headers, now=now),
            status=status or 200,
        )
    if code == "4016":
        return RequestFailure(
            "ONEBOUND_ACCOUNT_DISABLED",
            "万邦账户余额不足（4016），已暂停调用，请管理员充值后在设置中恢复使用",
            "account",
            status=status or 200,
        )
    if code == "4007":
        return RequestFailure(
            "ONEBOUND_ACCOUNT_DISABLED",
            "万邦账户已停用（4007），已暂停调用，请管理员核对后在设置中恢复使用",
            "account",
            status=status or 200,
        )
    if code == "4005":
        return RequestFailure(
            "ONEBOUND_ACCOUNT_DISABLED",
            "万邦 API Key 或签名无效（4005），已暂停调用，请管理员核对企业配置后恢复使用",
            "account",
            status=status or 200,
        )
    if code == "4006":
        return RequestFailure(
            "ONEBOUND_AUTH_FAILED",
            "万邦接口已停用（4006），请联系管理员检查万邦控制台接口状态",
            "interface",
            status=status or 200,
        )
    if code == "4012":
        return RequestFailure(
            "ONEBOUND_AUTH_FAILED",
            "万邦尚未开通该接口权限（4012），请联系管理员在万邦控制台添加该 API",
            "interface",
            status=status or 200,
        )
    if code == "4009":
        return RequestFailure(
            "ONEBOUND_SERVER_ERROR",
            "万邦网关维护中（4009），请稍后查询原请求结果，勿重复下单或支付",
            "",
            status=status or 200,
            retryable=True,
        )
    if code == "2000":
        return RequestFailure(
            "ONEBOUND_REQUEST_INVALID",
            "万邦买家授权已失效或目标未找到（2000）",
            "request",
            status=status or 200,
        )
    if code == "4003":
        return RequestFailure(
            "ONEBOUND_REQUEST_INVALID",
            "万邦请求参数无效（4003），请核对商品或订单参数",
            "request",
            status=status or 200,
        )
    if code in {"4004", "4010", "4014", "4015"}:
        return RequestFailure(
            "ONEBOUND_REQUEST_INVALID",
            f"万邦拒绝调用{detail}，请核对接入配置与接口权限",
            "request",
            status=status or 200,
        )
    return RequestFailure(
        "ONEBOUND_SERVER_ERROR",
        f"万邦未确认接口结果{detail}，请查询原请求，勿重复下单或支付",
        "",
        status=status or 200,
        retryable=True,
    )


def _classify_ozon(status: int, headers, codes: list[str], text: str, detail: str, interface: str) -> RequestFailure:
    """Ozon 优先按 HTTP 状态码与 gRPC 业务 code 分类，不依赖英文错误文案。"""
    if status == 429 or "8" in codes or any(v in text for v in ("too_many_requests", "rate_limit_exceeded", "rate limit exceeded")):
        return RequestFailure("OZON_RATE_LIMITED", "Ozon 接口限流，将自动退避后重试", "account", retry_after(headers), status or 429)
    if any(marker in text for marker in _ACCOUNT_DISABLED_MARKERS):
        return RequestFailure("OZON_ACCOUNT_DISABLED", "Ozon 已停用该账号的 API，请在授权配置核对并重新测试连接", "account", status=status or 403)
    if status == 401 or "16" in codes:
        return RequestFailure("OZON_AUTH_FAILED", "Ozon 凭据无效或已失效，请在授权配置重新核对并测试连接", "credential", status=401)
    if status == 403 or "7" in codes:
        if interface == "/v1/seller/info":
            return RequestFailure("OZON_ACCOUNT_DISABLED", "Ozon 拒绝账号基础权限访问，请在授权配置核对 Key 或账号状态后重新测试连接", "account", status=403)
        return RequestFailure("OZON_AUTH_FAILED", "Ozon 当前 API Key 缺少该接口权限，请核对角色权限", "interface", status=403)
    if status >= 500 or status == 408 or (status >= 400 and any(code in {"4", "13", "14"} for code in codes)):
        return RequestFailure("OZON_SERVER_ERROR", "Ozon 服务暂时不可用", status=status or 503, retryable=True)
    if status == 400 or "3" in codes:
        return RequestFailure("OZON_REQUEST_INVALID", f"平台明确拒绝请求{detail}，请检查参数与业务回执", "request", status=status or 400)
    if any(v in text for v in ("forbidden", "access_denied", "permission_denied")):
        return RequestFailure("OZON_AUTH_FAILED", "Ozon 接口访问被拒绝，请核对权限", "interface", status=status or 403)
    return RequestFailure("OZON_REQUEST_INVALID", f"平台明确拒绝请求{detail}，请检查参数与业务回执", "request", status=status)


def classify_response(platform, status, headers, raw, *, method="", interface="", now=None):
    """HTTP 状态优先；正常业务状态仅按平台和具体接口契约识别。"""
    # S3 HeadObject 的 404 是“对象尚不存在”的查询事实，上传前会正常出现。
    # SDK 仍接收原始 404；仅限流与审计不将它当成接口拒绝。
    if platform == "image_hosting:s3" and method.upper() == "HEAD" and status == 404:
        return None
    try:
        body = json.loads(raw) if raw else {}
    except (ValueError, UnicodeError):
        body = {}
    body = body if isinstance(body, dict) else {}
    if (status == 200 and platform == "gw.open.1688.com"
            and interface == "alibaba.trade.getLogisticsInfos.buyerView"
            and body.get("errorCode") == "500_2"
            and not (body.get("error") or body.get("errors") or body.get("error_code"))):
        # 与 1688 客户端一致：未发货是空物流结果，不计失败，也不阻止原请求。
        return None
    if (status == 200 and platform == "onebound"
            and interface == "sys/shop_bind_list"
            and str(body.get("error_code") or "").strip() == "2000"
            and "request need user authorized" not in str(body.get("reason") or "").lower()):
        # shop_bind_list 的 2000 表示未查到匹配记录，不是异常失败。
        return None
    failed = status >= 400 or _failed_envelope(platform, body)
    if not failed:
        return None
    parts = [body.get(k) for k in ("error", "errors", "message", "msg", "code", "error_code", "errorCode") if body.get(k)]
    text = json.dumps(parts, ensure_ascii=False).casefold()
    # 非 JSON 错误页只用于判别，不进入审计日志。
    if status >= 400 and not parts:
        text = raw[:4096].decode("utf-8", errors="replace").casefold()
    if platform == "image_hosting:public" and status in (401, 403):
        code = "IMAGE_HOSTING_PUBLIC_AUTH_REQUIRED" if status == 401 else "IMAGE_HOSTING_PUBLIC_ACCESS_DENIED"
        return RequestFailure(code, "图片地址拒绝匿名读取，请检查桶公开权限和公开地址", "request", status=status)
    prefix = re.sub(r"[^A-Z0-9_]", "_", platform.upper())
    codes = platform_error_codes(raw, platform=platform)
    detail = "（错误码：" + "、".join(codes) + "）" if codes else ""
    if platform == "onebound":
        return _classify_onebound(status, headers, body, detail, now=time.time() if now is None else now)
    if platform == "ozon":
        return _classify_ozon(status, headers, codes, text, detail, interface)
    if platform == "yandex" and (status == 400 or (status == 200 and "BAD_REQUEST" in codes)):
        # 参数互斥错误也会写 Forbidden，不能据此阻断整个费用接口。
        return RequestFailure(prefix + "_REQUEST_INVALID", f"平台明确拒绝请求{detail}，请检查参数与业务回执", "request", status=status)
    if platform.startswith("ai:") and status == 402:
        return RequestFailure(prefix + "_PAYMENT_REQUIRED", "AI Provider 余额不足或计费配置不可用，请检查额度与计费状态", "request", status=status)
    if (platform == "gw.open.1688.com" and status < 500
            and status not in (401, 420, 429)
            and (body.get("errorCode") or body.get("error_code")) == "gw.APIACLDecline"):
        return RequestFailure(prefix + "_AUTH_FAILED", "1688 应用未获该接口权限（gw.APIACLDecline），请核对应用解决方案与接口授权", "interface", status=status)
    if any(marker in text for marker in _ACCOUNT_DISABLED_MARKERS):
        return RequestFailure(prefix + "_ACCOUNT_DISABLED", "平台已停用该账号的 API，请在授权配置核对并重新测试连接", "account", status=status)
    if "revoked" in text:
        return RequestFailure(prefix + "_CREDENTIAL_REVOKED", "平台凭据已撤销，请在授权配置重新授权", "credential", status=status)
    if status in (420, 429) or any(v in text for v in ("too_many_requests", "rate_limit_exceeded", "rate limit exceeded")):
        scope = "account"
        resume_at = retry_after(headers)
        if platform == "yandex":
            until_header = _header(headers, "X-RateLimit-Resource-Until")
            if until_header or "resource" in text:
                scope = "interface"
                resume_at = resume_at or _parse_retry_value(until_header, now=time.time())
            elif "parallel requests" in text:
                scope = "quota"
        return RequestFailure(prefix + "_RATE_LIMITED", "平台限流，将等待冷却后自动恢复", scope, resume_at, status or 429)
    if status == 401 or any(v in text for v in ("invalid_token", "token_expired", "invalid access token", "token expired")):
        return RequestFailure(prefix + "_AUTH_FAILED", "当前凭据失效，请在授权配置刷新或重新授权", "credential", status=401)
    if status == 403 or any(v in text for v in ("forbidden", "access_denied", "permission_denied")):
        return RequestFailure(prefix + "_AUTH_FAILED", "接口访问被拒绝，请核对该接口权限", "interface", status=403)
    if status >= 500 or status == 408:
        return RequestFailure(prefix + "_SERVER_ERROR", "平台服务暂时不可用", status=status, retryable=True)
    return RequestFailure(prefix + "_REQUEST_INVALID", f"平台明确拒绝请求{detail}，请检查参数与业务回执", "request", status=status)


def response_quota_pause(platform, headers, *, now=None):
    now = time.time() if now is None else now
    if platform == "yandex" and _header(headers, "X-RateLimit-Resource-Remaining") == "0":
        return RequestFailure(
            "YANDEX_RESOURCE_LIMIT",
            "该接口资源配额已用完，将等待平台恢复时间",
            "interface",
            _parse_retry_value(_header(headers, "X-RateLimit-Resource-Until"), now=now),
            420,
        )
    return None


def _ozon_reset_at(headers, *, now: float) -> float | None:
    """解析 Ozon 限流窗口重置时间，兼容相对秒数、Unix 时间戳与 HTTP 日期；最多向后 60 秒。"""
    reset_raw = _header(headers, "Ratelimit-Reset") or _header(headers, "X-RateLimit-Reset")
    if not reset_raw:
        return None
    try:
        value = float(reset_raw)
    except ValueError:
        parsed = _parse_retry_value(reset_raw, now=now)
        return min(parsed, now + 60) if parsed is not None else None
    if value > 1_000_000_000:
        return max(now + 0.1, min(value, now + 60))
    if 0 < value <= 60:
        return now + value
    return None


def response_rate_pause(platform, headers, *, now=None) -> float | None:
    """Ozon 响应头 Ratelimit-Remaining: 0 时仅暂停进程内存令牌桶，不落阻断表。"""
    now = time.time() if now is None else now
    if platform == "ozon" and _header(headers, "Ratelimit-Remaining") == "0":
        return _ozon_reset_at(headers, now=now) or now + 1.0
    return None


# 余量低于上限的 20%（无上限头时低于 10 次）才开始均匀放行，配额充足时不影响突发吞吐。
PACE_LOW_RATIO = 0.2
PACE_LOW_REMAINING = 10


def _non_negative_int(value: str) -> int | None:
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if number >= 0 else None


def response_quota_pace(platform, headers, *, now=None) -> QuotaPace | None:
    """配额将尽但未归零时，把剩余次数均匀摊到重置前，避免一口气打到 0 再被动冷却。"""
    now = time.time() if now is None else now
    if platform == "ozon":
        scope = "account"
        remaining = _non_negative_int(_header(headers, "Ratelimit-Remaining"))
        limit = _non_negative_int(_header(headers, "Ratelimit-Limit") or _header(headers, "X-RateLimit-Limit"))
        until = _ozon_reset_at(headers, now=now)
    elif platform == "yandex":
        scope = "interface"
        remaining = _non_negative_int(_header(headers, "X-RateLimit-Resource-Remaining"))
        limit = _non_negative_int(_header(headers, "X-RateLimit-Resource-Limit"))
        until = _parse_retry_value(_header(headers, "X-RateLimit-Resource-Until"), now=now)
    else:
        return None
    # 余量为 0 由暂停/冷却处理；缺少重置时间无法计算节奏。
    if not remaining or until is None or until <= now:
        return None
    threshold = max(1.0, limit * PACE_LOW_RATIO) if limit else PACE_LOW_REMAINING
    if remaining > threshold:
        return None
    return QuotaPace(scope, (until - now) / remaining, until)
