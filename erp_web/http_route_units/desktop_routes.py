"""桌面主动等待与回执路由；不持有业务或 Agent 生命周期。"""
import logging

from erp_web.facades import desktop_facade
from erp_web.schemas.requests import validate_request_payload, RequestValidationError
from erp_web.services.desktop_connection_service import DesktopUnavailable

logger = logging.getLogger(__name__)

POST_HANDLERS = {
    '/api/desktop/connect': desktop_facade.connect,
    '/api/desktop/poll': desktop_facade.poll,
    '/api/desktop/result': desktop_facade.complete,
    '/api/desktop/asset': desktop_facade.upload_asset,
    '/api/desktop/disconnect': desktop_facade.disconnect,
    '/api/desktop-handoff/create': desktop_facade.create_handoff,
    '/api/desktop-handoff/status': desktop_facade.handoff_status,
    '/api/desktop-handoff/resolve': desktop_facade.resolve_handoff,
    '/api/desktop-handoff/acknowledge': desktop_facade.acknowledge_handoff,
    '/api/desktop-handoff/installers': desktop_facade.desktop_installers,
}
HANDLED_PATHS = frozenset(POST_HANDLERS)


def handle_post(handler, parsed):
    action = POST_HANDLERS.get(parsed.path)
    if action is None:
        return False
    body = validate_request_payload(handler.read_body(), endpoint=handler.path)
    try:
        payload = action(body)
    except DesktopUnavailable as exc:
        handler.send_json({'ok': False, 'error': str(exc), 'error_code': exc.code}, 409)
        return True
    except RequestValidationError:
        raise
    except (ValueError, KeyError) as exc:
        raise RequestValidationError(str(exc)) from exc
    try:
        handler.send_json(payload)
    except (BrokenPipeError, ConnectionResetError):
        # 网关或客户端主动断开长轮询/回执连接时安静收尾，不重复发送 500 也不重放已标记 sent 的调用。
        logger.warning('Desktop response connection closed before write: %s', parsed.path)
    return True
