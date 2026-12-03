from __future__ import annotations

import os
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

import argon2
import pytest
import requests

_REAL_SERVE_FOREVER = socketserver.BaseServer.serve_forever
_REAL_PASSWORD_HASHER = argon2.PasswordHasher
_REAL_SQLITE_CONNECT = sqlite3.connect
_MAIN_SQLITE_POOL: dict[str, list["_PooledTestConnection"]] = {}


def _fast_test_serve_forever(self, poll_interval: float = 0.01):
    """缩短测试内临时 HTTPServer shutdown 轮询间隔（默认 0.5s -> 0.01s），不改变请求处理语义。"""
    return _REAL_SERVE_FOREVER(self, poll_interval=poll_interval)


def _fast_test_password_hasher(*args, **kwargs):
    """测试内沿用真实 Argon2id 算法但使用轻量参数，避免大量并发哈希反复分配 64 MiB 内存。"""
    if not args and not kwargs:
        return _REAL_PASSWORD_HASHER(time_cost=1, memory_cost=8192, parallelism=1)
    return _REAL_PASSWORD_HASHER(*args, **kwargs)


def _drain_pool_for_path(path: str) -> None:
    stack = _MAIN_SQLITE_POOL.pop(path, None)
    if stack:
        for conn in stack:
            conn._real_close()


class _PooledTestConnection(sqlite3.Connection):
    """单测主线程内按路径与 inode 复用空闲 SQLite 连接，避免高频短连接反复重解析 schema 与映射 WAL。"""

    _pool_path: str | None = None
    _pool_ino: tuple[int, int] | None = None
    _default_isolation_level: str | None = ""
    _checked_out: bool = True

    def execute(self, sql, *args, **kwargs):
        if isinstance(sql, str) and "journal_mode" in sql.lower() and self._pool_path:
            _drain_pool_for_path(self._pool_path)
        return super().execute(sql, *args, **kwargs)

    def close(self) -> None:
        if not self._checked_out:
            return
        path = self._pool_path
        if path is None or threading.current_thread() is not threading.main_thread():
            self._checked_out = False
            self._pool_path = None
            super().close()
            return
        try:
            if self.in_transaction:
                self.rollback()
            self.row_factory = None
            self.text_factory = str
            self.set_trace_callback(None)
            self.isolation_level = self._default_isolation_level
            self.execute("PRAGMA foreign_keys = OFF")
        except sqlite3.Error:
            self._checked_out = False
            self._pool_path = None
            super().close()
            return
        self._checked_out = False
        _MAIN_SQLITE_POOL.setdefault(path, []).append(self)

    def _real_close(self) -> None:
        self._pool_path = None
        self._checked_out = False
        try:
            super().close()
        except sqlite3.Error:
            pass


def _drain_test_sqlite_pool() -> None:
    while _MAIN_SQLITE_POOL:
        _, stack = _MAIN_SQLITE_POOL.popitem()
        for conn in stack:
            conn._real_close()


def _fast_test_sqlite_connect(database, *args, **kwargs):
    try:
        raw_path = os.fspath(database)
    except TypeError:
        raw_path = str(database)
    is_uri = bool(kwargs.get("uri"))
    if (
        sys.platform == "win32"
        or threading.current_thread() is not threading.main_thread()
        or kwargs.get("factory") is not None
        or is_uri
        or raw_path == ":memory:"
        or args
        or not set(kwargs).issubset({"timeout"})
    ):
        # 特殊连接（如只读 URI、自定义 factory、跨线程连接）前先关闭同路径空闲池连接，避免锁冲突。
        if not is_uri and raw_path != ":memory:" and threading.current_thread() is threading.main_thread():
            try:
                _drain_pool_for_path(os.path.abspath(raw_path))
            except (TypeError, OSError):
                pass
        return _REAL_SQLITE_CONNECT(database, *args, **kwargs)
    path = os.path.abspath(raw_path)
    timeout_ms = int(float(kwargs.get("timeout", 5.0)) * 1000)
    try:
        st = os.stat(path)
        current_ino: tuple[int, int] | None = (st.st_dev, st.st_ino)
    except OSError:
        current_ino = None
    stack = _MAIN_SQLITE_POOL.get(path)
    while stack:
        conn = stack.pop()
        if current_ino is not None and conn._pool_ino == current_ino:
            conn._checked_out = True
            try:
                conn.execute(f"PRAGMA busy_timeout = {timeout_ms}")
                return conn
            except sqlite3.Error:
                conn._real_close()
                continue
        conn._real_close()
    conn = _REAL_SQLITE_CONNECT(database, factory=_PooledTestConnection, **kwargs)
    try:
        st = os.stat(path)
        conn._pool_ino = (st.st_dev, st.st_ino)
    except OSError:
        conn._pool_ino = None
    conn._default_isolation_level = conn.isolation_level
    conn._pool_path = path
    conn._checked_out = True
    return conn


socketserver.BaseServer.serve_forever = _fast_test_serve_forever
argon2.PasswordHasher = _fast_test_password_hasher
sqlite3.connect = _fast_test_sqlite_connect


APP_DIR = Path(__file__).resolve().parents[1]
EXTERNAL_BASE_URL = os.environ.get("ERP_TEST_BASE_URL", "").rstrip("/")

if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """将共用 session 级 backend_server 的用例归入同一 xdist 组，避免多 worker 重复拉起服务进程。"""
    group = pytest.mark.xdist_group("backend_server")
    for item in items:
        if "backend_server" in getattr(item, "fixturenames", ()):
            item.add_marker(group)


@pytest.fixture(autouse=True)
def _isolated_app_context(tmp_path: Path) -> Iterator[None]:
    """每个测试自动换到独立 AppContext（tmp 下的 SQLite/配置根）。

    context 挂载的有状态服务（db/products/config/research/pydantic_messages/
    exchange_rates）因此绝不会把测试数据写进真实仓库；需要把 context 绑定
    到测试自己目录的用例，再嵌套一层 temp_app_context 即可。
    """
    from tests.runtime_test_utils import temp_app_context

    try:
        with temp_app_context(tmp_path / "__ctx__", lazy_db=True):
            yield
    finally:
        _drain_test_sqlite_pool()


@pytest.fixture()
def app_dir(_isolated_app_context: None) -> Path:
    """运行时文件统一写入当前测试的临时应用目录。"""
    from erp_web.context import get_context

    return get_context().paths.app_dir


@pytest.fixture
def release_guard_dir(tmp_path, monkeypatch):
    """使用真实文件锁，仅替换服务器专属的账号和目录权限设置。"""
    from deploy import release_server
    from erp_web.release_guard import ACTIVITIES

    def prepare(directory):
        directory.mkdir(exist_ok=True)
        for name in ('admission', 'active', 'server', *ACTIVITIES):
            (directory / name).touch()

    monkeypatch.setattr(release_server, 'prepare_guard', prepare)
    directory = tmp_path / 'release-control'
    prepare(directory)
    return directory


def _server_ready(base_url: str) -> bool:
    try:
        response = requests.get(f"{base_url}/api/account/session", timeout=3)
        return response.status_code == 200
    except requests.RequestException:
        return False


def _available_local_port() -> int:
    """Reserve an ephemeral loopback port long enough to choose the test URL."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _prepare_backend_test_app_dir(app_dir: Path) -> None:
    """Copy non-secret runtime configuration needed by API integration tests."""
    source_config = APP_DIR / "config"
    target_config = app_dir / "config"
    if source_config.exists():
        shutil.copytree(
            source_config,
            target_config,
            ignore=shutil.ignore_patterns(
                ".env",
                ".env.*",
                "app_config.json",
                "store_config.json",
                "ai_config.snapshot.json",
                "local-backup",
            ),
        )


@pytest.fixture(scope="session")
def backend_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    if EXTERNAL_BASE_URL:
        base_url = EXTERNAL_BASE_URL
        parsed = urlsplit(base_url)
        port = int(parsed.port or os.environ.get("ERP_PORT", "5050"))
        server_app_dir = APP_DIR
    else:
        port = _available_local_port()
        base_url = f"http://127.0.0.1:{port}"
        server_app_dir = tmp_path_factory.mktemp("backend-server")
        _prepare_backend_test_app_dir(server_app_dir)
        from tests.account_test_utils import _password_hash
        from erp_web.stores.account_store import AccountStore
        AccountStore(server_app_dir / "accounts.sqlite3").create_user(
            "test-admin@example.com", "测试管理员", _password_hash(), admin=True,
        )

    process: subprocess.Popen[str] | None = None
    if not _server_ready(base_url):
        env = os.environ.copy()
        env["ERP_SKIP_OPEN_BROWSER"] = "1"
        env["ERP_NO_BROWSER"] = "1"
        env["ERP_PORT"] = str(port)
        env["ERP_APP_DIR"] = str(server_app_dir)
        process = subprocess.Popen(
            [sys.executable, "-m", "erp_web.server"],
            cwd=str(APP_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.time() + 20
        while time.time() < deadline:
            if _server_ready(base_url):
                break
            if process.poll() is not None:
                stderr = process.stderr.read() if process.stderr else ""
                raise RuntimeError(f"ERP backend exited early: {stderr}")
            time.sleep(0.5)
        else:
            raise RuntimeError(f"ERP backend did not become ready on port {port}.")
    client = requests.Session()
    email = os.environ.get("ERP_TEST_EMAIL", "test-admin@example.com")
    password = os.environ.get("ERP_TEST_PASSWORD", "仅用于隔离测试目录的管理员密码")
    response = client.post(base_url + "/api/account/login", json={"email": email, "password": password}, timeout=10)
    assert response.status_code == 200, "业务集成测试须提供有效的测试账号。"
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    class BackendUrl(str):
        pass
    authenticated_url = BackendUrl(base_url)
    authenticated_url.client = client
    yield authenticated_url
    client.close()
    if process:
        if process.poll() is None:
            process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


@pytest.fixture()
def sample_product() -> dict:
    return {
        "name": "Stage 3A backend test product",
        "brand": "Generic",
        "model": "T-3A",
        "materials": ["ABS"],
        "package_includes": ["Main unit", "Manual"],
        "source": {
            "title": "Stage 3A backend test product",
            "source_url": "https://detail.1688.com/offer/123456.html",
            "source_platform": "1688",
            "weight_kg": "0.5",
            "dimensions": {"length_cm": "20", "width_cm": "15", "height_cm": "10"},
            "image_pool": [
                {
                    "id": "sample-ml-image",
                    "url": "ml-id:TEST-PICTURE-1",
                    "platform_picture_id": "TEST-PICTURE-1",
                    "origin": "source",
                    "status": "ready",
                    "selected": True,
                    "is_main": True,
                    "order": 0,
                    "platforms": ["mercadolibre"],
                }
            ],
        },
        "drafts": {
            "mercadolibre": {
                "enabled": True,
                "platform": "mercadolibre",
                "platforms": ["mercadolibre"],
                "site": "CBT",
                "title": "Stage 3A backend test product",
                "description": "Manual imported product for backend tests. Reusable. Easy to clean.",
                "category_id": "CBT100",
                "target_sites": [
                    {
                        "platform": "mercadolibre",
                        "site": "CBT",
                        "language": "en-US",
                        "listing_currency": "USD",
                        "sites_to_sell": [
                            {"site_id": "MLM", "logistic_type": "remote"}
                        ],
                    }
                ],
                "pricing": {
                    "targets": {
                        "mercadolibre:cbt": {
                            "listing_currency": "USD",
                            "applied_price": {"amount": "19.99", "currency": "USD"},
                        }
                    }
                },
                "available_quantity": "3",
                "condition": "new",
                "listing_type_id": "gold_special",
                "images": [
                    {"asset_id": "sample-ml-image", "role": "main", "order": 0}
                ],
                "attributes": {"BRAND": "Generic", "MODEL": "T-3A"},
                "package_dimensions": {
                    "length_cm": "20",
                    "width_cm": "15",
                    "height_cm": "10",
                    "weight_kg": "0.5",
                },
            }
        },
    }
