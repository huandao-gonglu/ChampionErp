"""在评估的临时应用注册开发桌面。模型认证和网络请求仍由桌面 LocalApi 处理。"""

import json
import os
import sqlite3
import subprocess
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Thread, Timer


class DesktopError(ValueError):
    """只向报告和终端提供不含账号、凭据或响应正文的错误。"""


def desktop_target(model):
    if model.get("api_location") != "desktop":
        return None
    keys = ("api_device_id", "api_connection_id", "provider_id", "base_url", "model")
    if not model.get("enabled", True) or not all(model.get(key) for key in keys):
        raise DesktopError("当前桌面模型未启用或绑定不完整，请在开发版 ERP 重新保存模型连接。")
    return {key: model[key] for key in keys}


def _account(root):
    # global.chat 取自开发根工作区，只允许对应账号，不遍历其他桌面身份。
    try:
        with closing(sqlite3.connect((root / "accounts.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT email FROM users WHERE workspace='.'").fetchall()
    except sqlite3.Error:
        raise DesktopError("无法读取开发环境的账号索引，请先在开发版 ERP 登录。") from None
    if len(rows) != 1 or not rows[0][0]:
        raise DesktopError("未找到唯一的开发根工作区账号，请检查本机 ERP 配置。")
    return rows[0][0]


def _send(proc, message):
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def _receive(proc):
    line = proc.stdout.readline()
    if not line:
        raise EOFError
    return json.loads(line)


@contextmanager
def _process(root, model, limit):
    electron = root / "front/node_modules/electron"
    try:
        executable = electron / "dist" / (electron / "path.txt").read_text().strip()
    except OSError:
        raise DesktopError("缺少开发桌面 Electron，请先在 front 安装前端依赖。") from None
    origin = (
        os.getenv("CHAMPION_ERP_BACKEND_URL")
        or os.getenv("ERP_DESKTOP_BACKEND_URL")
        or os.getenv("VITE_DEV_PROXY_TARGET")
        or f"http://127.0.0.1:{os.getenv('ERP_PORT') or '5050'}"
    ).rstrip("/")
    registration = dict(email=_account(root), origin=origin, model=model, limit=limit)
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)
    with tempfile.TemporaryDirectory(prefix="erp-eval-desktop-") as directory:
        try:
            proc = subprocess.Popen(
                [executable, Path(__file__).with_suffix(".cjs"), directory],
                cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            )
        except OSError:
            raise DesktopError("无法启动开发桌面 Electron，请检查 front 的依赖安装。") from None
        with proc:
            timer = Timer(30, proc.kill)
            timer.start()
            try:
                try:
                    _send(proc, registration)
                    hello = _receive(proc)
                    if not hello.get("ready") or (limit and not hello.get("api_device_token")):
                        raise EOFError
                except (OSError, EOFError, ValueError):
                    raise DesktopError(
                        "未能打开当前桌面模型。请使用原设备及开发账号，核对 CHAMPION_ERP_BACKEND_URL "
                        "与开发桌面站点一致，并检查本机已保存的 API 连接。"
                    ) from None
                finally:
                    timer.cancel()
                yield proc, hello
            finally:
                try:
                    proc.stdin.close()
                    proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()


def preflight(root, model):
    """只核对已有设备及本地连接，不向模型发送请求。"""
    with _process(root, model, 0):
        pass


@contextmanager
def _relay(connections, proc, token):
    key = connections.connect(api_device_token=token)["connection_id"]

    def poll():
        while True:
            for call in connections.poll(key)["calls"]:
                if not call.get("cancel") and call.get("operation") != "api.request":
                    raise DesktopError("评估桌面仅接受主模型请求。")
                _send(proc, call)

    def receive():
        while True:
            connections.complete(key, _receive(proc))

    def serve(action):
        try:
            action()
        except (EOFError, OSError, ValueError, RuntimeError):
            pass
        finally:
            # 断线唤醒在途 SDK 请求，不重试、重放或切换连接。
            connections.disconnect(key)

    # 长响应期间仍须轮询，维持租期并及时传递取消信号。
    threads = [Thread(target=serve, args=(action,), daemon=True) for action in (poll, receive)]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        connections.disconnect(key)
        threads[0].join(timeout=2)


@contextmanager
def connect_desktop(root, model, limit, connections):
    with _process(root, model, limit) as (proc, hello):
        with _relay(connections, proc, hello["api_device_token"]):
            yield
