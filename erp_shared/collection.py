"""采集页面身份和验证状态的共享规则。"""
import re
from urllib.parse import parse_qs, urlsplit

VERIFICATION_REASONS = frozenset({"LOGIN", "CAPTCHA", "SLIDER", "SECURITY", "ROBOT"})
WAIT_MESSAGE = "等待人工验证：请在采集浏览器的原商品页完成登录或验证码，完成后自动继续。"


def extract_1688_offer_id(url_or_id: str) -> str:
    """按商品详情路径优先识别编号，不把其他网站的同名参数当作 1688 商品。"""
    text = str(url_or_id or "").strip()
    if re.fullmatch(r"[0-9]{6,}", text):
        return text
    try:
        url = urlsplit(text)
        host = url.hostname or ""
    except ValueError:
        return ""
    if url.scheme not in ("http", "https") or not (host == "1688.com" or host.endswith(".1688.com")):
        return ""
    match = re.fullmatch(r"/offer/([0-9]+)(?:\.html)?/?", url.path, re.I)
    if match:
        return match[1]
    query = parse_qs(url.query)
    fields = {"offerid", "productid", "itemid"}
    if host == "ma.m.1688.com" and url.path == "/offer":
        fields.add("id")
    ids = {value for key, values in query.items() if key.lower() in fields
           for value in values if re.fullmatch(r"[0-9]{6,}", value)}
    if ids:
        return ids.pop() if len(ids) == 1 else ""
    match = re.fullmatch(r"/([0-9]{8,})\.html", url.path, re.I)
    return match[1] if match else ""


def collection_link_key(url: str) -> str:
    """清单保留原始网址，只有可识别的 1688 商品跨网址去重。"""
    offer_id = extract_1688_offer_id(url)
    return f"1688:{offer_id}" if offer_id else url


def same_collection_page(expected_url: str, current_url: str) -> bool:
    expected, current = urlsplit(expected_url), urlsplit(current_url)
    if expected.scheme not in {"http", "https"} or not expected.hostname:
        return False
    if expected._replace(fragment="") == current._replace(fragment=""):
        return True
    # 浏览器验证只接受详情页，不把含有相同查询参数的登录页当成目标页。
    return bool(
        expected.hostname == current.hostname == "detail.1688.com"
        and expected.path == current.path
        and re.fullmatch(r"/offer/\d+\.html", expected.path)
    )
