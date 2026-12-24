"""当前桌面连接的进程内调用关联；不持久化任务、不重放已发送操作。"""
from __future__ import annotations

import asyncio
import hashlib
import re
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
import secrets
from threading import Condition, Event, Thread
import time
from typing import Any, Callable
from uuid import uuid4

from erp_shared.desktop import validate_action
from .capability_errors import BusinessCapabilityError

_connection = ContextVar('desktop_connection', default='')
_connection_session = ContextVar('desktop_connection_session', default='')
_connection_client = ContextVar('desktop_connection_client', default='')
# 网页手动图片操作与 AI 图片/采集工具借用本账号唯一在线桌面时只开放 Canvas 图片动作与采集读取；
# 授权写入、CLI 与本机配置仍须由桌面本机发起。
_delegated = ContextVar('desktop_delegated', default=False)
DELEGATED_OPERATIONS = frozenset({'canvas.check', 'canvas.edit', 'canvas.accounts', 'collect.read'})
RECONNECTABLE_OPERATIONS = frozenset({'canvas.check', 'canvas.edit', 'canvas.accounts'})


class DesktopUnavailable(BusinessCapabilityError):
    def __init__(
        self,
        message='本机连接不可用，请在桌面端连接后重试。',
        *,
        outcome_unknown=False,
        code=None,
    ):
        resolved_code = code or ('DESKTOP_RESULT_UNKNOWN' if outcome_unknown else 'DESKTOP_UNAVAILABLE')
        super().__init__(resolved_code, message,
                         details={'outcome_unknown': True} if outcome_unknown else None)
        self.outcome_unknown = outcome_unknown


def current_desktop_connection():
    return _connection.get()


def current_desktop_client():
    return _connection_client.get()


def is_desktop_connected(connection_id: str) -> bool:
    if not connection_id:
        return False
    from erp_web.context import get_context
    return get_context().desktop_connections.is_connected(connection_id)


def server_worker_context():
    """常驻服务继承业务空间，但不能继承碰巧启动它的请求所绑定的设备。"""
    context = copy_context()
    context.run(_connection.set, '')
    context.run(_connection_session.set, '')
    context.run(_connection_client.set, '')
    context.run(_delegated.set, False)
    return context


def desktop_unavailable_reason(connection_id=None):
    """只核对本次操作的连接，不探测浏览器或挑选同账号的其他设备。"""
    key = current_desktop_connection() if connection_id is None else connection_id
    if not key:
        return '当前操作需要本机执行器，请从桌面端发起。'
    from erp_web.context import get_context
    if not get_context().desktop_connections.is_connected(key):
        return '发起操作的桌面连接已断开，请在原桌面端重新登录。'
    return ''


@contextmanager
def bind_desktop_connection(connection_id, *, session_hash='', client=''):
    token = _connection.set(connection_id or '')
    session_token = _connection_session.set(session_hash or '')
    client_token = _connection_client.set(client or '')
    flag = _delegated.set(False)
    try:
        yield
    finally:
        _delegated.reset(flag)
        _connection_client.reset(client_token)
        _connection_session.reset(session_token)
        _connection.reset(token)


def delegate_connection_id():
    """网页手动图片操作可借用的本账号唯一在线桌面；没有或多台在线时返回空，由网页改走桌面交接。"""
    from erp_web.context import get_context
    return get_context().desktop_connections.delegate_connection()


@contextmanager
def delegate_desktop_connection():
    """请求未携带本机连接时借用本账号唯一在线桌面，仅允许 Canvas 图片动作；后续批次线程沿用这次绑定。"""
    key = '' if current_desktop_connection() else delegate_connection_id()
    if not key:
        yield
        return
    token = _connection.set(key)
    flag = _delegated.set(True)
    try:
        yield
    finally:
        _delegated.reset(flag)
        _connection.reset(token)


@dataclass
class _Call:
    message: dict[str, Any]
    sent: bool = False
    done: Event = field(default_factory=Event)
    reply: dict[str, Any] | None = None
    assets: dict[str, dict] = field(default_factory=dict)
    parts: deque = field(default_factory=deque)
    next_part: int = 0
    size: int = 0
    wake: Callable[[], None] | None = None


@dataclass
class _Connection:
    api_device_id: str = ''
    session_hash: str = ''
    client: str = ''
    notified_update_key: tuple[str, str] | None = None
    touched: float = field(default_factory=time.monotonic)
    queue: deque = field(default_factory=deque)
    calls: dict[str, _Call] = field(default_factory=dict)
    polling: bool = False
    poll_generation: int = 0


class DesktopConnections:
    LEASE_SECONDS = 60
    RECONNECT_WAIT_SECONDS = 8.0

    def __init__(self, *, session_validator=None, update_checker=None):
        self.session_validator = session_validator
        self.update_checker = update_checker
        self.condition = Condition()
        self.connections: dict[str, _Connection] = {}
        self.stopped = Event()
        self.worker = Thread(target=self._expire, name='desktop-connections', daemon=True)
        self.worker.start()

    def _check_update(self, client: str):
        if not client:
            return None
        checker = self.update_checker
        if checker is None:
            from .desktop_version_policy import available_update
            checker = available_update
        try:
            return checker(client)
        except Exception:
            return None

    def connect(self, *, session_hash='', client='', api_device_token=''):
        if api_device_token and not re.fullmatch(r'[0-9a-f]{64}', api_device_token):
            raise ValueError('桌面设备凭据无效。')
        device_id = hashlib.sha256(api_device_token.encode()).hexdigest() if api_device_token else ''
        with self.condition:
            if self.stopped.is_set():
                raise DesktopUnavailable()
            if self.session_validator is not None and not self.session_validator(session_hash):
                raise DesktopUnavailable('登录会话已失效，请重新登录。')
            key = secrets.token_urlsafe(32)
            self.connections[key] = _Connection(session_hash=session_hash, client=str(client or ''), api_device_id=device_id)
            self.condition.notify_all()
            return {'ok': True, 'connection_id': key}

    def _get(self, key):
        connection = self.connections.get(key)
        if connection is None:
            raise DesktopUnavailable()
        if (time.monotonic() - connection.touched > self.LEASE_SECONDS
                or (self.session_validator is not None and not self.session_validator(connection.session_hash))):
            self.disconnect(key)
            raise DesktopUnavailable()
        return connection

    def validate_connection(self, key, *, session_hash=''):
        with self.condition:
            connection = self._get(key)
            if self.session_validator is not None and connection.session_hash != session_hash:
                raise DesktopUnavailable('桌面连接不属于当前登录会话。')
            connection.touched = time.monotonic()
        return key

    def is_connected(self, key):
        with self.condition:
            try:
                self._get(key)
            except DesktopUnavailable:
                return False
            return True

    def video_identity(self, key: str) -> tuple[str, str, set[str]]:
        """视频回传必须属于原设备和已认证的当前连接，业务库不保存设备凭据。"""
        with self.condition:
            connection = self._get(key)
            if not connection.api_device_id:
                raise DesktopUnavailable("当前桌面没有可验证的设备身份，请重新登录。")
            active = {hashlib.sha256(k.encode()).hexdigest() for k, value in list(self.connections.items())
                      if value.api_device_id == connection.api_device_id and self._live(k)}
            return connection.api_device_id, hashlib.sha256(key.encode()).hexdigest(), active

    def video_devices(self) -> set[str]:
        with self.condition:
            return {device for k in list(self.connections)
                    if self._live(k) and (device := self.connections[k].api_device_id)}

    def has_video_device(self) -> bool:
        return bool(self.video_devices())

    def matches_api_device(self, key, device_id):
        with self.condition:
            return bool(device_id and self._live(key) and self.connections[key].api_device_id == device_id)

    def api_connection(self, device_id):
        """只匹配本账号持有对应设备凭据的桌面，不借用其他在线设备。"""
        with self.condition:
            live = [k for k in list(self.connections) if self.matches_api_device(k, device_id)]
            if len(live) != 1:
                raise DesktopUnavailable('请在配置本机 API 的电脑上打开 ERP 桌面端并登录当前账号。')
            return live[0]

    async def api_parts(self, device_id, params, timeout):
        """一次 SDK 请求对应一次投递。回执按序唤醒读取方，提前结束时取消桌面请求。"""
        from .ai_run_cancellation import check_cancellation

        # 桌面轮询响应上限为 96 MiB，给 JSON 元数据和更新通知留出空间。
        if len(params.get('data', '')) > 92 * 1024 * 1024:
            raise DesktopUnavailable('本机 API 请求内容过大，请减少图片数量或缩小图片后重试。')
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        deadline = loop.time() + timeout
        message = {'id': uuid4().hex, 'operation': 'api.request', 'params': params, 'timeout': timeout}
        call = _Call(message, wake=lambda: loop.call_soon_threadsafe(ready.set))
        with self.condition:
            key = self.api_connection(device_id)
            connection = self._get(key)
            connection.calls[message['id']] = call
            connection.queue.append(message)
            self.condition.notify_all()
        try:
            while True:
                check_cancellation()
                left = deadline - loop.time()
                if left <= 0:
                    raise DesktopUnavailable('等待本机 API 响应超时。', outcome_unknown=call.sent)
                with self.condition:
                    ready.clear()
                    parts = list(call.parts)
                    call.parts.clear()
                    done = call.done.is_set()
                for part in parts:
                    yield part
                if done:
                    reply = call.reply or {}
                    if not reply.get('ok'):
                        raise DesktopUnavailable(reply.get('error') or '本机 API 请求失败。', outcome_unknown=call.sent)
                    return
                try:
                    await asyncio.wait_for(ready.wait(), min(left, 0.25))
                except TimeoutError:
                    pass
        finally:
            self._release_call(connection, key, call)

    def delegate_connection(self):
        with self.condition:
            live = [key for key in list(self.connections) if self._live(key)]
        return live[0] if len(live) == 1 else ''

    def _live(self, key):
        try:
            self._get(key)
        except DesktopUnavailable:
            return False
        return True

    def revoke_sessions(self, token_hash=None):
        with self.condition:
            for key, connection in list(self.connections.items()):
                if token_hash is None or connection.session_hash == token_hash:
                    self.disconnect(key)

    def disconnect(self, key):
        with self.condition:
            connection = self.connections.pop(key, None)
            if connection:
                for call in connection.calls.values():
                    if call.done.is_set():
                        continue
                    call.reply = {'ok': False, 'error': '桌面连接已断开；已发送的操作不会自动重发。',
                                  'error_code': 'DESKTOP_RESULT_UNKNOWN' if call.sent else 'DESKTOP_UNAVAILABLE',
                                  'outcome_unknown': call.sent}
                    call.done.set()
                    if call.wake:
                        call.wake()
            self.condition.notify_all()

    def poll(self, key, *, wait_seconds=15, client=''):
        with self.condition:
            connection = self._get(key)
            # 网关/链路闪断后客户端可能在旧长轮询尚未退出前重发 poll；由新轮询按代次接管，
            # 旧轮询立即返回空列表且不消费队列，避免返回 400 触发整条连接断开误杀在途任务。
            connection.poll_generation += 1
            my_generation = connection.poll_generation
            connection.polling = True
            connection.touched = time.monotonic()
            if client:
                connection.client = str(client)
            effective_client = connection.client
            previous_update_key = connection.notified_update_key
            self.condition.notify_all()
        deadline = time.monotonic() + min(15, max(0, wait_seconds))
        try:
            initial_update = self._check_update(effective_client)
            initial_key = (initial_update['version'], initial_update['minimum']) if initial_update else None
            has_unnotified_update = bool(initial_key and initial_key != previous_update_key)
            with self.condition:
                while (
                    not connection.queue
                    and not has_unnotified_update
                    and key in self.connections
                    and connection.poll_generation == my_generation
                    and time.monotonic() < deadline
                ):
                    self.condition.wait(deadline - time.monotonic())
                if connection.poll_generation != my_generation:
                    return {'ok': True, 'calls': []}
                self._get(key)
                connection.touched = time.monotonic()
                messages = []
                while connection.queue:
                    # 图片模型的请求可能很大，单独投递。其余调用留给下一次轮询，尚未发送。
                    if messages and connection.queue[0].get('operation') == 'api.request':
                        break
                    message = connection.queue.popleft()
                    call = connection.calls.get(message['id'])
                    if message.get('cancel'):
                        messages.append(message)
                    elif call and not call.done.is_set():
                        call.sent = True
                        messages.append(message)
                        if message.get('operation') == 'api.request':
                            break
                effective_client = connection.client
            final_update = initial_update if has_unnotified_update else self._check_update(effective_client)
            final_key = (final_update['version'], final_update['minimum']) if final_update else None
            with self.condition:
                if self.connections.get(key) is connection and connection.poll_generation == my_generation:
                    connection.notified_update_key = final_key
            response: dict[str, Any] = {'ok': True, 'calls': messages}
            if final_update is not None:
                response['desktop_update'] = final_update
            return response
        finally:
            with self.condition:
                if connection.poll_generation == my_generation:
                    connection.polling = False

    def complete(self, key, reply):
        with self.condition:
            connection = self._get(key)
            connection.touched = time.monotonic()
            call = connection.calls.get(reply['id'])
            if call is None or not call.sent or call.done.is_set():
                # 取消、过期和重复回执不改变任何领域结果。
                return {'ok': True, 'accepted': False}
            if 'api_part' in reply:
                if not call.wake or reply.get('ok') is not True or not isinstance(reply['api_part'], dict):
                    raise ValueError('当前调用不支持 API 分段回执。')
                part = reply['api_part']
                seq = part.get('seq')
                if type(seq) is not int or seq < 0 or seq > call.next_part:
                    raise ValueError('本机 API 分段序号无效。')
                if seq < call.next_part:
                    return {'ok': True, 'accepted': True}
                if seq == 0:
                    if (set(part) != {'seq', 'status', 'content_type'} or type(part['status']) is not int
                            or not isinstance(part['content_type'], str) or len(part['content_type']) > 512
                            or not part['content_type'].isprintable() or not part['content_type'].isascii()):
                        raise ValueError('本机 API 响应头无效。')
                elif set(part) != {'seq', 'data'} or not part['data'] or seq > 100000:
                    raise ValueError('本机 API 分段数据无效。')
                data = part.get('data', '')
                if not isinstance(data, str) or len(data) > 2 * 1024 * 1024 or call.size + len(data) > 128 * 1024 * 1024:
                    raise ValueError('本机 API 响应超过大小上限。')
                call.size += len(data)
                call.next_part += 1
                call.parts.append(part)
                call.wake()
                return {'ok': True, 'accepted': True}
            call.reply = reply
            call.done.set()
            if call.wake:
                call.wake()
            self.condition.notify_all()
            return {'ok': True, 'accepted': True}

    def accept_asset(self, key, call_id, asset):
        from erp_web.context import get_context
        from .desktop_asset_service import save_collected_asset
        with self.condition:
            connection = self._get(key)
            connection.touched = time.monotonic()
            call = connection.calls.get(call_id)
            if call is None or not call.sent or call.done.is_set() or call.message['operation'] != 'collect.read':
                raise DesktopUnavailable('本机采集调用已结束，不再接受素材。')
        saved = save_collected_asset(get_context().paths.app_dir, asset)
        with self.condition:
            if call.done.is_set():
                raise DesktopUnavailable('本机调用已结束，不再接受素材。')
            call.assets[asset['url']] = saved
        return {'ok': True}

    def _find_replacement(self, *, delegated: bool, session_hash: str) -> str:
        if delegated:
            live = [item for item in list(self.connections) if self._live(item)]
            return live[0] if len(live) == 1 else ''
        if not session_hash:
            return ''
        if self.session_validator is not None and not self.session_validator(session_hash):
            return ''
        live = [
            item for item in list(self.connections)
            if self._live(item) and self.connections[item].session_hash == session_hash
        ]
        return live[0] if len(live) == 1 else ''

    def _acquire_connection(self, key: str, *, operation: str, check, deadline: float):
        """获取可用连接；仅对尚未发出的 Canvas 新调用允许等待同一登录会话短时重连。"""
        with self.condition:
            try:
                return key, self._get(key)
            except DesktopUnavailable:
                if operation not in RECONNECTABLE_OPERATIONS:
                    raise
                delegated = _delegated.get()
                session_hash = _connection_session.get()
                if not delegated and not session_hash:
                    raise
                wait_deadline = min(time.monotonic() + self.RECONNECT_WAIT_SECONDS, time.monotonic() + max(0.0, deadline - time.time()))
                while not self.stopped.is_set():
                    replacement = self._find_replacement(delegated=delegated, session_hash=session_hash)
                    if replacement:
                        _connection.set(replacement)
                        return replacement, self.connections[replacement]
                    if session_hash and self.session_validator is not None and not self.session_validator(session_hash):
                        raise DesktopUnavailable('登录会话已失效，请重新登录。')
                    remaining = wait_deadline - time.monotonic()
                    if remaining <= 0:
                        raise DesktopUnavailable()
                    self.condition.wait(min(0.25, remaining))
                    check()
                raise DesktopUnavailable()

    def call(self, operation, params, *, timeout=180):
        from .external_request_context import request_context
        from .ai_run_cancellation import check_cancellation
        key = current_desktop_connection()
        if not key:
            raise DesktopUnavailable(desktop_unavailable_reason(key))
        if _delegated.get() and operation not in DELEGATED_OPERATIONS:
            raise DesktopUnavailable(desktop_unavailable_reason(''))
        params = validate_action(operation, params)
        ctx = request_context('desktop://local', timeout=timeout, source='desktop')
        deadlines = [time.time() + timeout]
        if ctx.deadline_at is not None:
            deadlines.append(ctx.deadline_at)
        deadline = min(deadlines)
        call = _Call({'id': uuid4().hex, 'operation': operation, 'params': params,
                      'timeout': max(0.01, deadline - time.time())})
        def check():
            check_cancellation()
            if ctx.cancellation_check:
                ctx.cancellation_check()
            if ctx.cancel is not None and ctx.cancel.is_set():
                raise DesktopUnavailable('本机操作已取消；已发送的操作需要核对。', outcome_unknown=call.sent)
            if time.time() >= deadline:
                if call.sent:
                    raise DesktopUnavailable('等待本机操作超时；已发送的操作需要核对。', outcome_unknown=True)
                if self.is_connected(current_desktop_connection() or key):
                    raise DesktopUnavailable(
                        '等待本机操作超时，此操作尚未发送到桌面端。',
                        outcome_unknown=False,
                        code='DESKTOP_CALL_TIMEOUT',
                    )
                raise DesktopUnavailable('本机连接已断开，等待超时且操作尚未发送到桌面端。', outcome_unknown=False)
        check()
        active_key, connection = self._acquire_connection(key, operation=operation, check=check, deadline=deadline)
        with self.condition:
            connection = self._get(active_key)
            connection.calls[call.message['id']] = call
            connection.queue.append(call.message)
            self.condition.notify_all()
        try:
            while not call.done.wait(0.1):
                check()
            reply = call.reply or {}
            if not reply.get('ok'):
                error = DesktopUnavailable(reply.get('error') or '本机操作失败。', outcome_unknown=bool(reply.get('outcome_unknown')))
                if not error.outcome_unknown:
                    error.code = reply.get('error_code') or error.code
                if isinstance(reply.get('trace'), dict) and reply['trace']:
                    error.trace = dict(reply['trace'])
                raise error
            result = reply.get('result')
            if not isinstance(result, dict):
                raise DesktopUnavailable('本机执行器返回了无效结果。', outcome_unknown=call.sent)
            return {**result, 'uploaded_assets': dict(call.assets)} if operation == 'collect.read' else result
        finally:
            self._release_call(connection, active_key, call)

    def _release_call(self, connection, active_key, call):
        with self.condition:
            connection.calls.pop(call.message['id'], None)
            if not call.done.is_set() and call.sent and active_key in self.connections:
                connection.queue.append({'id': call.message['id'], 'cancel': True})
                self.condition.notify_all()
            if not call.sent:
                connection.queue = deque(m for m in connection.queue if m['id'] != call.message['id'])

    def _expire(self):
        while not self.stopped.wait(2):
            with self.condition:
                for key, connection in list(self.connections.items()):
                    if (time.monotonic() - connection.touched > self.LEASE_SECONDS
                            or (self.session_validator is not None and not self.session_validator(connection.session_hash))):
                        self.disconnect(key)

    def close(self):
        self.stopped.set()
        with self.condition:
            for key in list(self.connections):
                self.disconnect(key)
        self.worker.join(timeout=3)


def call_desktop(operation, params=None, *, timeout=180):
    from erp_web.context import get_context
    return get_context().desktop_connections.call(operation, params or {}, timeout=timeout)


def desktop_request(func):
    """只接收 Electron 代理注入的当前连接，不从模型或业务请求体选择设备。"""
    from functools import wraps
    @wraps(func)
    def wrapped(handler, *args, **kwargs):
        headers = getattr(handler, 'headers', None)
        key = str(headers.get('X-Champion-Desktop', '') or '') if headers else ''
        client = str(headers.get('X-Champion-Client', '') or '') if headers else ''
        from urllib.parse import urlsplit
        path = urlsplit(handler.path).path
        # Electron 主进程使用原生 HTTP。普通网页不能注册执行器或领取本机调用。
        if path.startswith('/api/desktop/') and headers and any(
            headers.get(name) for name in ('Origin', 'Sec-Fetch-Mode', 'Sec-Fetch-Site')
        ):
            handler.send_json({'ok': False, 'error': '桌面连接协议仅供本机执行器使用。',
                               'error_code': 'DESKTOP_PROTOCOL_FORBIDDEN'}, 403)
            return
        if path.startswith(('/api/account/', '/api/admin/')):
            key = ''
        if not getattr(handler, 'desktop_scope_allowed', True):
            key = ''
        session_hash = ''
        if key:
            from erp_web.context import get_context
            from erp_web.http_request import validate_request_metadata
            from erp_web.schemas.requests import RequestValidationError
            try:
                validate_request_metadata(handler)
                from .account_request import current_session
                session = current_session()
                session_hash = session.token_hash if session else ''
                get_context().desktop_connections.validate_connection(key, session_hash=session_hash)
            except RequestValidationError as exc:
                handler.send_json({'ok': False, 'error': str(exc), 'error_code': exc.error_code}, exc.status_code)
                return
            except DesktopUnavailable as exc:
                handler.send_json({'ok': False, 'error': str(exc), 'error_code': exc.code}, 409)
                return
        with bind_desktop_connection(key, session_hash=session_hash, client=client):
            return func(handler, *args, **kwargs)
    return wrapped
