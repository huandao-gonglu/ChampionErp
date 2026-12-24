"""SSE 事件订阅唤醒、会话校验缓存与 SQLite 轻量连接的回归测试。"""

from __future__ import annotations

import io
import os
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from erp_web.db import ErpDatabase
from erp_web.http_handler import Handler
from erp_web.services.ai_conversation_event_stream import ConversationEventStream
from erp_web.services.ai_chat_run_registry import AiChatRunRegistry
from erp_web.stores.account_store import AccountStore
from erp_web.stores.pydantic_message_store import PydanticMessageStore


def test_conversation_event_stream_wakes_immediately_on_save(tmp_path: Path) -> None:
    db = ErpDatabase(tmp_path / "erp.sqlite3")
    store = PydanticMessageStore(db)
    conversation_id = "conversation_global_chat_" + "a" * 32
    chunks: list[bytes] = []

    stream = ConversationEventStream(
        conversation_id=conversation_id,
        after_history_version=0,
        message_store=store,
        keepalive_interval=15.0,
        max_duration=15.0,
    )

    started = threading.Event()
    finished = threading.Event()

    def writer(chunk: bytes) -> None:
        chunks.append(chunk)
        if chunk == b": keepalive\n\n":
            started.set()

    def run_stream() -> None:
        stream.stream(writer)
        finished.set()

    thread = threading.Thread(target=run_stream, daemon=True)
    thread.start()
    assert started.wait(timeout=2.0)

    t0 = time.monotonic()
    store.save(conversation_id, [ModelRequest(parts=[UserPromptPart(content="hello")])])
    assert finished.wait(timeout=2.0)
    elapsed = time.monotonic() - t0
    thread.join(timeout=1.0)

    assert elapsed < 1.0
    assert any(b'"resync_required"' in chunk and b'"history_version": 1' in chunk for chunk in chunks)


@pytest.mark.parametrize("released_before_subscribe", [False, True])
def test_final_release_notifies_without_another_history_commit(tmp_path, released_before_subscribe):
    store = PydanticMessageStore(ErpDatabase(tmp_path / "erp.sqlite3"))
    registry = AiChatRunRegistry()
    cid = "conversation_global_chat_" + "7" * 32
    assert registry.acquire(cid)
    version = store.save(cid, [ModelRequest(parts=[UserPromptPart("查询库存")])]).history_version
    chunks = []

    def finish():
        registry.release(cid)
        store.notify_version_changed(cid)

    def write(chunk):
        chunks.append(chunk)
        if chunk.startswith(b":"):
            finish()

    if released_before_subscribe:
        finish()
    ConversationEventStream(
        conversation_id=cid, after_history_version=version, after_run_active=True,
        is_run_active=registry.is_active, message_store=store, max_duration=0.5,
    ).stream(write)
    assert chunks[-1].startswith(b'data: {"type": "resync_required"')
    assert len(chunks) == (1 if released_before_subscribe else 2)
    assert store.get_version(cid) == version


def test_conversation_event_stream_stops_promptly_on_store_close(tmp_path: Path) -> None:
    db = ErpDatabase(tmp_path / "erp.sqlite3")
    store = PydanticMessageStore(db)
    conversation_id = "conversation_global_chat_" + "b" * 32
    started = threading.Event()
    finished = threading.Event()

    stream = ConversationEventStream(
        conversation_id=conversation_id,
        after_history_version=0,
        message_store=store,
        keepalive_interval=15.0,
        max_duration=15.0,
    )

    def writer(chunk: bytes) -> None:
        if chunk == b": keepalive\n\n":
            started.set()

    thread = threading.Thread(
        target=lambda: (stream.stream(writer), finished.set()),
        daemon=True,
    )
    thread.start()
    assert started.wait(timeout=2.0)

    t0 = time.monotonic()
    store.close()
    assert finished.wait(timeout=2.0)
    assert time.monotonic() - t0 < 1.0
    thread.join(timeout=1.0)


def test_conversation_event_stream_does_not_busy_poll_when_idle(tmp_path: Path) -> None:
    db = ErpDatabase(tmp_path / "erp.sqlite3")
    store = PydanticMessageStore(db)
    conversation_id = "conversation_global_chat_" + "c" * 32
    calls = 0
    original_get_version = store.get_version

    def counting_get_version(cid: str) -> int:
        nonlocal calls
        calls += 1
        return original_get_version(cid)

    store.get_version = counting_get_version  # type: ignore[method-assign]
    chunks: list[bytes] = []
    stream = ConversationEventStream(
        conversation_id=conversation_id,
        after_history_version=0,
        message_store=store,
        keepalive_interval=0.15,
        max_duration=0.35,
    )
    stream.stream(chunks.append)

    assert chunks
    assert all(chunk == b": keepalive\n\n" for chunk in chunks)
    # 初始检查 + 最多 2~3 次 keepalive 唤醒，远少于忙轮询。
    assert calls <= 5


def test_write_sse_chunk_caches_session_check_and_stops_immediately_on_revoke(
    tmp_path: Path,
) -> None:
    account_store = AccountStore(tmp_path / "accounts.sqlite3")
    user = account_store.create_user(
        "admin@example.com",
        "Admin",
        "hash-1",
        admin=True,
    )
    _, session = account_store.create_session(user["id"], "hash-1")

    validation_calls = 0
    original_session_valid = account_store.session_valid

    def counting_session_valid(token_hash: str) -> bool:
        nonlocal validation_calls
        validation_calls += 1
        return original_session_valid(token_hash)

    account_store.session_valid = counting_session_valid  # type: ignore[method-assign]

    handler = object.__new__(Handler)
    handler.account_session = session
    handler.server = SimpleNamespace(account_runtime=SimpleNamespace(store=account_store))
    handler.wfile = io.BytesIO()

    # 同一校验周期内连续写出多个 SSE 分块，只查询一次账号库。
    handler.write_sse_chunk(b"data: 1\n\n")
    handler.write_sse_chunk(b"data: 2\n\n")
    handler.write_sse_chunk(b"data: 3\n\n")
    assert validation_calls == 1

    # 撤销会话后立即生效，下一分块立刻中止事件流。
    account_store.revoke_session(session.token_hash)
    with pytest.raises(BrokenPipeError):
        handler.write_sse_chunk(b"data: 4\n\n")
    assert validation_calls == 2


def test_erp_database_connect_skips_repeated_init_and_preserves_wal_and_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "erp.sqlite3"
    db = ErpDatabase(db_path)

    create_calls = 0
    chmod_calls = 0
    original_create = db._create_private_database_file
    original_restrict = db._restrict_database_file_permissions

    def count_create() -> None:
        nonlocal create_calls
        create_calls += 1
        original_create()

    def count_restrict() -> None:
        nonlocal chmod_calls
        chmod_calls += 1
        original_restrict()

    monkeypatch.setattr(db, "_create_private_database_file", count_create)
    monkeypatch.setattr(db, "_restrict_database_file_permissions", count_restrict)

    for _ in range(5):
        assert db.get_pydantic_message_history_version("conversation_global_chat_" + "d" * 32) == 0

    assert create_calls == 0
    assert chmod_calls == 0

    conn = sqlite3.connect(db_path)
    try:
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()
    assert journal_mode == "wal"
    if os.name != "nt":
        assert db_path.stat().st_mode & 0o777 == 0o600
