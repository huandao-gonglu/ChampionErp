"""桌面主动等待与回执路由；不持有业务或 Agent 生命周期。"""
import logging

from erp_shared.video_contracts import CHUNK_BYTES
from erp_web.facades import desktop_facade
from erp_web.schemas.requests import validate_request_payload, RequestValidationError
from erp_web.services.desktop_connection_service import DesktopUnavailable

logger = logging.getLogger(__name__)

POST_HANDLERS = {
    '/api/desktop/connect': desktop_facade.connect,
    '/api/desktop/video/claim': desktop_facade.video_claim,
    '/api/desktop/video/progress': desktop_facade.video_progress,
    '/api/desktop/video/read': desktop_facade.video_read,
    '/api/desktop/video/write': desktop_facade.video_write,
    '/api/desktop/video/report': desktop_facade.video_report,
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
    if parsed.path == '/api/desktop/video/write':
        metadata = {key: handler.headers.get('X-Video-' + key.replace('_', '-'), '')
                    for key in ('task_id', 'ticket', 'name', 'offset', 'size')}
        body = validate_request_payload(metadata, endpoint=handler.path)
        body["chunk"] = handler.read_binary_body(
            allowed_content_types=frozenset({"application/octet-stream"}), max_bytes=CHUNK_BYTES)
    else:
        body = validate_request_payload(handler.read_body(), endpoint=handler.path)
    status = 200
    try:
        payload = action(body)
    except DesktopUnavailable as exc:
        status = 409
        payload = {'ok': False, 'error': str(exc), 'error_code': exc.code}
    except RequestValidationError:
        raise
    except (ValueError, KeyError) as exc:
        raise RequestValidationError(str(exc)) from exc
    try:
        if isinstance(payload, bytes):
            handler.send_binary(payload, content_type="application/octet-stream", extra_headers={"Cache-Control": "no-store"})
        else:
            handler.send_json(payload, status)
    except (BrokenPipeError, ConnectionResetError):
        # 网关或客户端主动断开长轮询/回执连接时安静收尾，不重复发送 500 也不重放已标记 sent 的调用。
        logger.info('桌面连接已在响应写回前关闭，路径 %s', parsed.path)
    return True
