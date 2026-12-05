"""从普通查询声明派生 GET 路由，无需逐功能编写页面或 AI 适配。"""
from functools import partial
from urllib.parse import parse_qs

from erp_web.facades import business_data_facade as facade


def build_get_handlers(paths):
    return {path: partial(facade.business_query_payload, name) for path, name in paths.items()}


GET_HANDLERS = build_get_handlers(facade.BUSINESS_QUERY_PATHS)
GET_API_ROUTES = frozenset(GET_HANDLERS)


def _etag_matches(if_none_match: str, etag: str) -> bool:
    raw = str(if_none_match or "").strip()
    if not raw:
        return False
    if raw == "*":
        return True
    target = etag.removeprefix("W/").strip()
    for part in raw.split(","):
        candidate = part.strip()
        if candidate == "*" or (candidate and candidate.removeprefix("W/").strip() == target):
            return True
    return False


_CONDITIONAL_LIST_ETAGS = {
    "/api/drafts-index": facade.draft_list_etag,
    "/api/products-index": facade.product_list_etag,
}


def handle_get(handler, parsed):
    action = GET_HANDLERS.get(parsed.path)
    if action is None:
        return False
    query_params = parse_qs(parsed.query, keep_blank_values=True)
    etag_provider = _CONDITIONAL_LIST_ETAGS.get(parsed.path)
    if etag_provider is not None:
        etag = etag_provider(query_params)
        if etag:
            headers = getattr(handler, "headers", None)
            if_none_match = headers.get("If-None-Match", "") if headers is not None and hasattr(headers, "get") else ""
            if _etag_matches(if_none_match, etag):
                handler.send_response(304)
                handler.send_header("ETag", etag)
                handler.send_header("Cache-Control", "private, no-cache")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return True
            payload, status = action(query_params)
            if status == 200:
                handler.send_json(
                    payload,
                    status,
                    extra_headers={"ETag": etag, "Cache-Control": "private, no-cache"},
                )
            else:
                handler.send_json(payload, status)
            return True
    handler.send_json(*action(query_params))
    return True
