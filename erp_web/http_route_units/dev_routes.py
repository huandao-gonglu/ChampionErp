"""仅开发态显式开启的本机受控调试路由；生产默认 404 关闭。"""

from __future__ import annotations

from urllib.parse import ParseResult

from erp_web.schemas.requests import validate_request_payload
from erp_web.services import dev_image_probe_service

from .common import JsonRequestHandler

DEV_IMAGE_PROBE_PATH = "/api/dev/image-probe"


def handle_dev_image_probe(handler: JsonRequestHandler) -> None:
    if not dev_image_probe_service.is_dev_debug_enabled():
        handler.send_json({"ok": False, "error": "Not Found", "error_code": "NOT_FOUND"}, 404)
        return
    body = validate_request_payload(handler.read_body(), endpoint=DEV_IMAGE_PROBE_PATH)
    handler.send_json_with_keepalive(lambda: dev_image_probe_service.run_dev_image_probe(body))


POST_HANDLERS = {
    DEV_IMAGE_PROBE_PATH: handle_dev_image_probe,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)


def handle_post(handler: JsonRequestHandler, parsed: ParseResult) -> bool:
    route_handler = POST_HANDLERS.get(parsed.path)
    if route_handler is None:
        return False
    route_handler(handler)
    return True


__all__ = ["DEV_IMAGE_PROBE_PATH", "HANDLED_PATHS", "POST_HANDLERS", "handle_post"]
